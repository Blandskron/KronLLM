import uuid
from typing import Any, ClassVar

from django.contrib.auth.base_user import AbstractBaseUser, BaseUserManager
from django.db import models
from django.db.models.functions import Lower
from django.utils import timezone

from tenancy.models import OrganizationOwned, Project


def normal_email(value: str) -> str:
    """Una sola escritura por persona. La base la exige también."""
    return value.strip().lower()


class UserManager(BaseUserManager["User"]):
    def get_by_natural_key(self, username: str | None) -> User:
        return self.get(email=normal_email(username or ""))

    def create_user(self, email: str, password: str, **fields: Any) -> User:
        user = self.model(email=normal_email(email), **fields)
        user.set_password(password)
        user.save(using=self._db)
        return user


class User(AbstractBaseUser):
    """Una cuenta local (ADR-15). Es de la instancia: su lugar en una organización será un rol."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    email = models.EmailField("correo", unique=True)
    name = models.CharField("nombre", max_length=150, blank=True)
    is_active = models.BooleanField("activa", default=True)
    # Propietario de la instancia: lo tiene todo (T4-01). Solo lo da la instalación.
    is_owner = models.BooleanField("propietario", default=False, editable=False)
    created_at = models.DateTimeField("creada", auto_now_add=True)

    objects: ClassVar[UserManager] = UserManager()

    USERNAME_FIELD = "email"
    EMAIL_FIELD = "email"

    class Meta:
        verbose_name = "usuario"
        verbose_name_plural = "usuarios"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(
                condition=models.Q(email=Lower("email")), name="user_email_lowercase"
            ),
        ]

    def __str__(self) -> str:
        return self.email


class ApiKey(OrganizationOwned):
    """Con lo que entra una aplicación. No guarda la clave, solo su huella (ADR-13)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="api_keys")
    name = models.CharField("aplicación", max_length=63)
    # La parte pública de la clave.
    identifier = models.CharField("identificador", max_length=12, unique=True, editable=False)
    hash = models.CharField(max_length=64, editable=False)
    # Nombres de alias. Nulo es todos; una lista vacía, ninguno.
    aliases = models.JSONField("alias permitidos", null=True)
    # Solo destinos «local» (ADR-10): ningún alias la lleva a un proveedor externo.
    local_only = models.BooleanField("solo local", default=False)
    # T3-04: peticiones por minuto y a la vez. Nulo es sin límite.
    per_minute = models.PositiveIntegerField("por minuto", null=True)
    at_once = models.PositiveIntegerField("a la vez", null=True)
    created_at = models.DateTimeField("creada", auto_now_add=True)
    expires_at = models.DateTimeField("caduca", null=True)
    revoked_at = models.DateTimeField("revocada", null=True, editable=False)

    class Meta:
        verbose_name = "clave de API"
        verbose_name_plural = "claves de API"

    def __str__(self) -> str:
        return f"kllm_{self.identifier}"

    @property
    def state(self) -> str:
        if self.revoked_at is not None:
            return "revocada"
        expired = self.expires_at is not None and self.expires_at <= timezone.now()
        return "caducada" if expired else "activa"


class Membership(OrganizationOwned):
    """El rol de una cuenta en una organización (T4-01). Uno por organización."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="memberships")
    role = models.CharField(
        "rol",
        max_length=16,
        choices=[("admin", "admin"), ("developer", "developer"), ("viewer", "viewer")],
    )
    created_at = models.DateTimeField("creado", auto_now_add=True)

    class Meta:
        verbose_name = "rol en la organización"
        verbose_name_plural = "roles en la organización"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["organization", "user"], name="membership_one_per_organization"
            ),
            models.CheckConstraint(
                condition=models.Q(role__in=["admin", "developer", "viewer"]),
                name="membership_known_role",
            ),
        ]

    def __str__(self) -> str:
        return self.role


class AttemptCounter(models.Model):
    """Intentos dentro de un plazo. En la base: reiniciar el proceso no los devuelve."""

    # Huella de límite y sujeto: aquí no se guardan correos ni direcciones.
    key = models.CharField(primary_key=True, max_length=64)
    count = models.PositiveIntegerField(default=0)
    expires_at = models.DateTimeField(db_index=True)

    class Meta:
        verbose_name = "contador de intentos"
        verbose_name_plural = "contadores de intentos"

    def __str__(self) -> str:
        return self.key[:8]


class Policy(OrganizationOwned):
    """Mínimos de la organización o de un proyecto (T4-07). Un proyecto solo los endurece.

    Lo que vale para una clave es la suma de los dos: los modelos que permiten ambos, local si
    lo pide cualquiera y el tope menor.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    # Nulo: la de la organización.
    project = models.ForeignKey(Project, on_delete=models.CASCADE, null=True, related_name="+")
    # «proveedor/modelo». Nulo es todos.
    allowed = models.JSONField("modelos permitidos", null=True)
    local_only = models.BooleanField("solo local", default=False)
    max_output_tokens = models.PositiveIntegerField("salida máxima", null=True)
    created_at = models.DateTimeField("creada", auto_now_add=True)

    class Meta:
        verbose_name = "mínimos"
        verbose_name_plural = "mínimos"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["organization", "project"], name="policy_one_per_project"
            ),
            models.UniqueConstraint(
                fields=["organization"],
                condition=models.Q(project=None),
                name="policy_one_per_organization",
            ),
        ]

    def __str__(self) -> str:
        return str(self.project_id or self.organization_id)


class AdminToken(models.Model):
    """Con lo que una persona usa la API de administración (T4-08). Solo su huella (ADR-13).

    No es de ninguna organización: puede lo que pueda su cuenta en cada petición, así que quitarle
    un rol se nota en la siguiente. Siempre caduca.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="admin_tokens")
    name = models.CharField("para qué", max_length=63)
    # La parte pública del token.
    identifier = models.CharField("identificador", max_length=12, unique=True, editable=False)
    hash = models.CharField(max_length=64, editable=False)
    created_at = models.DateTimeField("creado", auto_now_add=True)
    expires_at = models.DateTimeField("caduca")
    revoked_at = models.DateTimeField("revocado", null=True, editable=False)
    # Como mucho una escritura por minuto: basta para saber si se sigue usando.
    used_at = models.DateTimeField("usado", null=True, editable=False)

    class Meta:
        verbose_name = "token de administración"
        verbose_name_plural = "tokens de administración"

    def __str__(self) -> str:
        return f"klat_{self.identifier}"

    @property
    def state(self) -> str:
        if self.revoked_at is not None:
            return "revocado"
        return "caducado" if self.expires_at <= timezone.now() else "activo"
