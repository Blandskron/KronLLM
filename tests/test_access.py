"""T1-03: la sesión de la consola y el límite de intentos."""

import re
from datetime import timedelta

import pytest
from django.conf import settings
from django.contrib.auth.decorators import login_not_required
from django.contrib.auth.hashers import check_password, make_password
from django.contrib.sessions.models import Session
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.http import HttpRequest, HttpResponse
from django.test import Client, override_settings
from django.urls import path
from django.utils import timezone
from simultaneous import simultaneous

from access.limits import Limit, TooManyAttempts, reset, spend
from access.models import AttemptCounter, User
from access.services import (
    ACCOUNT,
    ADDRESS,
    InvalidCredentials,
    NewUser,
    NotAnOwner,
    create_owner,
    log_in,
    log_out,
    owner_emails,
    recover_owner,
)
from config.settings import PASSWORD_HASHERS

EMAIL = "ana@example.com"
PASSWORD = "caballo-grapa-bateria"
NEW = "otra-frase-bien-larga"
SMALL = Limit("prueba", 3, timedelta(minutes=1))


@login_not_required
def enter(request: HttpRequest) -> HttpResponse:
    try:
        log_in(request, request.POST["email"], request.POST["password"])
    except InvalidCredentials:
        return HttpResponse("no", status=401)
    except TooManyAttempts as error:
        return HttpResponse(status=429, headers={"Retry-After": str(error.retry_after)})
    return HttpResponse("ok")


def leave(request: HttpRequest) -> HttpResponse:
    log_out(request)
    return HttpResponse("ok")


def private(request: HttpRequest) -> HttpResponse:
    return HttpResponse(str(request.user))


urlpatterns = [path("login/", enter), path("logout/", leave), path("private/", private)]
pytestmark = [pytest.mark.django_db, pytest.mark.urls(__name__)]


@pytest.fixture
def owner() -> User:
    return create_owner(NewUser(EMAIL, PASSWORD, "Ana"))


def client(address: str = "10.0.0.1") -> Client:
    return Client(REMOTE_ADDR=address, HTTP_HOST="localhost")


def post(browser: Client, email: str = EMAIL, password: str = PASSWORD) -> int:
    return browser.post("/login/", {"email": email, "password": password}).status_code


def inside(browser: Client) -> bool:
    return browser.get("/private/").status_code == 200


# --- Sesión


def test_a_session_from_start_to_end(owner: User) -> None:
    browser = client()
    assert browser.get("/private/").headers["Location"] == "/login/?next=/private/"

    assert post(browser, " ANA@example.com ") == 200
    assert browser.get("/private/").content.decode() == EMAIL

    key = browser.session.session_key
    browser.get("/logout/")
    assert not inside(browser)
    assert not Session.objects.filter(pk=key).exists()


def test_a_session_identifier_planted_before_is_useless(owner: User) -> None:
    browser = client()
    session = browser.session
    session["algo"] = 1
    session.save()
    planted = session.session_key
    browser.cookies[settings.SESSION_COOKIE_NAME] = str(planted)

    assert post(browser) == 200

    assert browser.session.session_key != planted
    assert not Session.objects.filter(pk=planted).exists()


def test_every_failure_looks_the_same(owner: User) -> None:
    assert post(client(), password="equivocada-del-todo") == 401
    assert post(client(), "nadie@example.com") == 401
    assert post(client(), "", "") == 401
    User.objects.update(is_active=False)
    assert post(client()) == 401


def test_a_disabled_account_loses_its_session(owner: User) -> None:
    browser = client()
    post(browser)
    User.objects.update(is_active=False)

    assert not inside(browser)


def test_a_session_ends_even_if_it_is_used(owner: User) -> None:
    browser = client()
    post(browser)
    until = Session.objects.get().expire_date

    assert timedelta(hours=11) < until - timezone.now() <= timedelta(hours=12)
    assert inside(browser)
    assert Session.objects.get().expire_date == until
    Session.objects.update(expire_date=timezone.now())
    assert not inside(browser)


def test_expired_sessions_are_removed_on_the_next_login(owner: User) -> None:
    post(client())
    old = Session.objects.get().pk
    Session.objects.update(expire_date=timezone.now())

    post(client())

    assert not Session.objects.filter(pk=old).exists()
    assert Session.objects.count() == 1


def test_a_rotated_key_keeps_sessions_until_it_is_retired(owner: User) -> None:
    browser = client()
    post(browser)

    with override_settings(SECRET_KEY="nueva", SECRET_KEY_FALLBACKS=[settings.SECRET_KEY]):
        assert inside(browser)
    browser = client()
    post(browser)
    with override_settings(SECRET_KEY="nueva", SECRET_KEY_FALLBACKS=[]):
        assert not inside(browser)


def test_a_form_from_another_site_is_rejected(owner: User) -> None:
    browser = Client(enforce_csrf_checks=True, HTTP_HOST="localhost")

    assert post(browser) == 403


def test_the_session_cookie_is_not_for_scripts(owner: User) -> None:
    browser = client()
    post(browser)
    cookie = browser.cookies["kronllm_session"]

    assert cookie["httponly"] is True
    assert cookie["samesite"] == "Lax"


# --- Límite de intentos


def test_an_account_is_limited_from_any_address(owner: User) -> None:
    for number in range(ACCOUNT.attempts):
        assert post(client(f"10.0.1.{number}"), password="mala") == 401

    browser = client("10.0.2.1")
    answer = browser.post("/login/", {"email": EMAIL, "password": PASSWORD})
    assert answer.status_code == 429
    assert 0 < int(answer.headers["Retry-After"]) <= ACCOUNT.window.total_seconds()
    assert not inside(browser)


@pytest.mark.parametrize(
    ("address", "neighbour"),
    [("10.0.0.1", "::ffff:10.0.0.1"), ("2001:db8::1", "2001:db8::ffff:1")],
)
def test_an_address_is_limited_with_any_account(
    address: str, neighbour: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    few = Limit(ADDRESS.name, 2, ADDRESS.window)
    monkeypatch.setattr("access.services.ADDRESS", few)

    answers = [post(client(address), f"{n}@example.com", "x") for n in range(2)]

    assert answers == [401, 401]
    assert post(client(neighbour), "otra@example.com", "x") == 429
    assert post(client("192.0.2.9"), "otra@example.com", "x") == 401


def test_entering_forgets_previous_mistakes(owner: User) -> None:
    for _ in range(2):
        for _ in range(ACCOUNT.attempts - 1):
            post(client(), password="mala")
        assert post(client()) == 200


def test_attempts_come_back_when_the_window_ends() -> None:
    for _ in range(SMALL.attempts):
        spend(SMALL, "a")
    with pytest.raises(TooManyAttempts):
        spend(SMALL, "a")
    spend(SMALL, "b")

    AttemptCounter.objects.update(expires_at=timezone.now())
    for _ in range(SMALL.attempts):
        spend(SMALL, "a")
    with pytest.raises(TooManyAttempts):
        spend(SMALL, "a")
    reset(SMALL, "a")
    spend(SMALL, "a")


def test_old_counters_are_removed_and_hold_no_personal_data() -> None:
    for number in range(5):
        spend(SMALL, f"persona{number}@example.com")
    AttemptCounter.objects.update(expires_at=timezone.now())

    spend(SMALL, EMAIL)

    counter = AttemptCounter.objects.get()
    assert "@" not in f"{counter.key} {counter}"


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
def test_simultaneous_attempts_are_all_counted() -> None:
    results = simultaneous(20, lambda _: spend(Limit("prueba", 10, SMALL.window), "a"))

    assert results.count(None) == 10
    assert sum(isinstance(result, TooManyAttempts) for result in results) == 10


# --- Cuenta


@pytest.mark.parametrize(
    ("email", "password"),
    [
        ("sin-arroba", PASSWORD),
        ("", PASSWORD),
        (EMAIL, "catorce-letras"),
        (EMAIL, "ana@example.com"),
        (EMAIL, ""),
    ],
)
def test_weak_accounts_are_rejected(email: str, password: str) -> None:
    with pytest.raises(ValidationError):
        NewUser(email, password).validate()


def test_the_password_is_never_visible(owner: User) -> None:
    assert PASSWORD not in repr(NewUser(EMAIL, PASSWORD))
    assert PASSWORD not in owner.password


def test_passwords_are_expensive_to_guess() -> None:
    # Los ajustes de verdad; el resto de la suite usa un coste mínimo.
    with override_settings(PASSWORD_HASHERS=PASSWORD_HASHERS):
        stored = make_password(PASSWORD)

        assert re.match(r"scrypt\$16384\$[^$]{20,}\$8\$5\$", stored)
        assert check_password(PASSWORD, stored)


def test_an_email_has_one_spelling(owner: User) -> None:
    with pytest.raises(IntegrityError), transaction.atomic():
        User.objects.create_user("ANA@Example.com", PASSWORD)
    with pytest.raises(IntegrityError), transaction.atomic():
        User.objects.filter(pk=owner.pk).update(email="Ana@example.com")


# --- Recuperación


def test_recovering_closes_sessions_and_unlocks(owner: User) -> None:
    browser = client()
    post(browser)
    for _ in range(ACCOUNT.attempts):
        post(client(), password="mala")
    User.objects.update(is_active=False)

    recover_owner("Ana@example.com", NEW)

    assert not inside(browser)
    assert post(client()) == 401
    assert post(client(), password=NEW) == 200
    assert owner_emails() == [EMAIL]


def test_only_an_owner_is_recovered(owner: User) -> None:
    User.objects.create_user("eva@example.com", PASSWORD)

    for email in ("eva@example.com", "nadie@example.com"):
        with pytest.raises(NotAnOwner):
            recover_owner(email, NEW)
    with pytest.raises(ValidationError):
        recover_owner(EMAIL, "corta")
    assert post(client()) == 200
