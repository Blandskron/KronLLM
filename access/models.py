import uuid
from typing import Any, ClassVar

from django.contrib.auth.base_user import AbstractBaseUser, BaseUserManager
from django.db import models
from django.db.models.functions import Lower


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
    # Será el rol ``platform.owner`` cuando existan los demás (T4-01).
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
