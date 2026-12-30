"""Ritmo, concurrencia y cortes compartidos entre réplicas, en Valkey o Redis (T5-02, ADR-04).

Cada operación es un guion Lua: se ejecuta entera en el servidor, sin carreras entre réplicas, y con
su reloj, así que las réplicas no necesitan relojes iguales. Las claves llevan una huella de lo que
identifican, nunca el valor: en Valkey no queda ni una clave de API ni un nombre de organización.

La dirección la elige quien instala, como la de la base: no la protege ``core.net``, que es para lo
que piden las peticiones. Valkey no guarda contenido ni respuestas.
"""

import hashlib
import logging
from collections.abc import Awaitable, Callable
from typing import Any, cast

import redis.asyncio as aredis
from redis.exceptions import RedisError

from core.secret import Secret

log = logging.getLogger("kronllm.valkey")
PREFIX = "kronllm:"
# Segundos.
CONNECT = 2.0
ANSWER = 2.0

# KEYS: cubo, en curso. ARGV: por minuto (-1 sin límite), a la vez (-1), quien ocupa, plazo de su
# hueco y espera si no hay hueco. Devuelve nil si entra, o los segundos que esperar, como texto.
_ADMIT = """
local t = redis.call('TIME')
local now = tonumber(t[1]) + tonumber(t[2]) / 1000000
local per_minute = tonumber(ARGV[1])
local at_once = tonumber(ARGV[2])
if at_once >= 0 then
  redis.call('ZREMRANGEBYSCORE', KEYS[2], '-inf', now)
  if redis.call('ZCARD', KEYS[2]) >= at_once then
    return ARGV[5]
  end
end
if per_minute >= 0 then
  local found = redis.call('HMGET', KEYS[1], 'tokens', 'at')
  local tokens = tonumber(found[1]) or per_minute
  local at = tonumber(found[2]) or now
  local rate = per_minute / 60
  tokens = math.min(per_minute, tokens + (now - at) * rate)
  if tokens < 1 then
    redis.call('HSET', KEYS[1], 'tokens', tostring(tokens), 'at', tostring(now))
    redis.call('EXPIRE', KEYS[1], 120)
    return tostring((1 - tokens) / rate)
  end
  redis.call('HSET', KEYS[1], 'tokens', tostring(tokens - 1), 'at', tostring(now))
  redis.call('EXPIRE', KEYS[1], 120)
end
if at_once >= 0 then
  redis.call('ZADD', KEYS[2], now + tonumber(ARGV[4]), ARGV[3])
  redis.call('EXPIRE', KEYS[2], math.ceil(tonumber(ARGV[4])) + 60)
end
return false
"""

# KEYS: corte. ARGV: clave, pausa. 1 si se puede enviar (y entonces quizá es la prueba), 0 si no.
_CLOSED_FOR = """
local t = redis.call('TIME')
local now = tonumber(t[1]) + tonumber(t[2]) / 1000000
local everyone = tonumber(redis.call('HGET', KEYS[1], 'until') or '0')
local mine = tonumber(redis.call('HGET', KEYS[1], 'until:' .. ARGV[1]) or '0')
local deadline = math.max(everyone, mine)
if deadline == 0 then return 1 end
if now < deadline then return 0 end
local probing = tonumber(redis.call('HGET', KEYS[1], 'probing') or '')
if probing and now - probing < tonumber(ARGV[2]) then return 0 end
redis.call('HSET', KEYS[1], 'probing', tostring(now))
return 1
"""

# KEYS: corte. ARGV: clave. Segundos hasta la próxima prueba, como texto.
_WAIT = """
local t = redis.call('TIME')
local now = tonumber(t[1]) + tonumber(t[2]) / 1000000
local everyone = tonumber(redis.call('HGET', KEYS[1], 'until') or '0')
local mine = tonumber(redis.call('HGET', KEYS[1], 'until:' .. ARGV[1]) or '0')
return tostring(math.max(0, math.max(everyone, mine) - now))
"""

# KEYS: corte. ARGV: clave, clase. Una respuesta buena cierra el corte de todos y el de esa clave.
_SUCCEEDED = """
redis.call('HDEL', KEYS[1], 'streak:' .. ARGV[2], 'keys:' .. ARGV[2], 'probing',
  'until', 'until:' .. ARGV[1])
"""

# KEYS: corte. ARGV: clave, clase, umbral, pausa, vida del corte.
_FAILED = """
local t = redis.call('TIME')
local now = tonumber(t[1]) + tonumber(t[2]) / 1000000
local count = redis.call('HINCRBY', KEYS[1], 'streak:' .. ARGV[2], 1)
local seen = redis.call('HGET', KEYS[1], 'keys:' .. ARGV[2])
if not seen then
  redis.call('HSET', KEYS[1], 'keys:' .. ARGV[2], ARGV[1])
elseif seen ~= ARGV[1] then
  redis.call('HSET', KEYS[1], 'keys:' .. ARGV[2], '*')
end
local probe_failed = redis.call('HDEL', KEYS[1], 'probing') == 1
redis.call('EXPIRE', KEYS[1], tonumber(ARGV[5]))
if count < tonumber(ARGV[3]) and not probe_failed then return end
local deadline = now + tonumber(ARGV[4])
local many = redis.call('HGET', KEYS[1], 'keys:' .. ARGV[2]) == '*'
local everyone = tonumber(redis.call('HGET', KEYS[1], 'until') or '0')
if many or (probe_failed and everyone > 0) then
  redis.call('HSET', KEYS[1], 'until', tostring(deadline))
else
  redis.call('HSET', KEYS[1], 'until:' .. ARGV[1], tostring(deadline))
end
redis.call('HDEL', KEYS[1], 'streak:' .. ARGV[2], 'keys:' .. ARGV[2])
"""


class ValkeyError(Exception):
    """No se pudo hablar con Valkey. Lo que decide qué hacer es quien llama."""


def _key(kind: str, *parts: object) -> str:
    """Una huella: lo que identifica no se puede leer en Valkey."""
    joined = "\x1f".join(str(part) for part in parts)
    return f"{PREFIX}{kind}:{hashlib.sha256(joined.encode()).hexdigest()[:32]}"


def tag(value: object) -> str:
    """Quién falla o quién ocupa, como huella corta."""
    return hashlib.sha256(str(value).encode()).hexdigest()[:16]


class Valkey:
    """Un cliente por proceso, con sus conexiones. Se cierra al parar."""

    def __init__(self, url: Secret[str]) -> None:
        self._client = aredis.Redis.from_url(
            url.reveal(),
            socket_connect_timeout=CONNECT,
            socket_timeout=ANSWER,
            decode_responses=True,
            health_check_interval=30,
        )
        self._admit = self._client.register_script(_ADMIT)
        self._closed_for = self._client.register_script(_CLOSED_FOR)
        self._wait = self._client.register_script(_WAIT)
        self._succeeded = self._client.register_script(_SUCCEEDED)
        self._failed = self._client.register_script(_FAILED)

    async def _run(
        self, script: Callable[..., Awaitable[Any]], keys: list[str], args: list[object]
    ) -> Any:
        try:
            return await script(keys=keys, args=args)
        except (RedisError, OSError) as error:
            # El texto de la biblioteca puede repetir la dirección, con su contraseña.
            raise ValkeyError(type(error).__name__) from None

    async def ping(self) -> None:
        try:
            await cast(Awaitable[Any], self._client.ping())
        except (RedisError, OSError) as error:
            raise ValkeyError(type(error).__name__) from None

    async def admit(
        self,
        who: object,
        per_minute: int | None,
        at_once: int | None,
        holder: str,
        lease: float,
        busy: float,
    ) -> float | None:
        keys = [_key("rate", who), _key("running", who)]
        args: list[object] = [
            -1 if per_minute is None else per_minute,
            -1 if at_once is None else at_once,
            holder,
            lease,
            busy,
        ]
        found = await self._run(self._admit, keys, args)
        return None if found is None else float(found)

    async def release(self, who: object, holder: str) -> None:
        try:
            await cast(Awaitable[Any], self._client.zrem(_key("running", who), holder))
        except (RedisError, OSError) as error:
            raise ValkeyError(type(error).__name__) from None

    async def closed_for(self, destination: object, key: object, pause: float) -> bool:
        found = await self._run(self._closed_for, [_key("breaker", destination)], [tag(key), pause])
        return bool(int(found))

    async def wait(self, destination: object, key: object) -> float:
        found = await self._run(self._wait, [_key("breaker", destination)], [tag(key)])
        return float(found)

    async def succeeded(self, destination: object, key: object, health: str) -> None:
        await self._run(self._succeeded, [_key("breaker", destination)], [tag(key), health])

    async def failed(
        self, destination: object, key: object, health: str, threshold: int, pause: float
    ) -> None:
        # Un corte olvidado caduca solo: una racha a medias no debe durar para siempre.
        life = int(pause * 20)
        args: list[object] = [tag(key), health, threshold, pause, life]
        await self._run(self._failed, [_key("breaker", destination)], args)

    async def aclose(self) -> None:
        await self._client.aclose()
