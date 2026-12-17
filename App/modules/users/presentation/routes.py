"""Account routes with an opaque session cookie."""

from collections.abc import Callable

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute

from App.modules.users.application.accounts import Accounts
from App.modules.users.domain.accounts import SESSION_AGE, Account
from App.modules.users.presentation.schemas import Credentials, Registration
from App.shared.presentation.errors import translates_errors


COOKIE = "insurance_session"


class AccountRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def validate(request: Request):
            try:
                return await handler(request)
            except RequestValidationError:
                raise HTTPException(422, detail="invalid_account_input") from None

        return validate


class CurrentAccount:
    """Finds the signed-in account of a request, for routes of other modules."""

    def __init__(self, accounts: Accounts):
        self.accounts = accounts

    @translates_errors
    def __call__(self, request: Request) -> Account:
        return self.accounts.session_account(request.cookies.get(COOKIE))


class AccountRoutes:
    def __init__(self, accounts: Accounts, *, always_secure: Callable[[], bool]):
        self.accounts = accounts
        self.always_secure = always_secure

    @translates_errors
    def register(self, body: Registration, request: Request, response: Response):
        token = self.accounts.register(body.email, body.password, request.cookies.get(COOKIE))
        return self._signed_in(request, response, body.email, token)

    @translates_errors
    def login(self, body: Credentials, request: Request, response: Response):
        token = self.accounts.login(body.email, body.password, request.cookies.get(COOKIE))
        return self._signed_in(request, response, body.email, token)

    @translates_errors
    def current_session(self, request: Request, response: Response):
        account = self.accounts.session_account(request.cookies.get(COOKIE))
        response.headers["Cache-Control"] = "no-store"
        return {"email": account.email, "reviewer": account.reviewer}

    def _signed_in(self, request: Request, response: Response, email: str, token: str):
        response.set_cookie(
            COOKIE, token, max_age=SESSION_AGE, httponly=True, samesite="lax",
            secure=request.url.scheme == "https" or self.always_secure(),
        )
        response.headers["Cache-Control"] = "no-store"
        return {"email": email}

    def router(self) -> APIRouter:
        router = APIRouter(prefix="/auth", route_class=AccountRoute)
        router.post("/register", status_code=201)(self.register)
        router.post("/login")(self.login)
        router.get("/session")(self.current_session)
        return router
