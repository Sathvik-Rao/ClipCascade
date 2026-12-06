import json
import logging
from urllib.parse import urljoin, urlsplit

import requests
from core.constants import *
from core.config import Config
from bs4 import BeautifulSoup
from utils.login_credential import (
    LOGIN_FORMAT,
    is_login_credential,
    legacy_login_credential,
)
from utils.ssl_helper import requests_verify_arg

# How many (server, username) pairs are remembered as moved to login format 2.
_REMEMBERED_ACCOUNTS_LIMIT = 32

SERVER_FORMAT_TOO_OLD = (
    "This server does not support the sign-in format of this ClipCascade "
    "version. Update the ClipCascade server "
    "first. Your password was not sent."
)
UPGRADE_NEEDS_PASSWORD = (
    "The server still keeps this account in the old sign-in format. Sign in "
    "once with your password to move it to the new format."
)
UPGRADE_REFUSED = (
    "The server asked for the old sign-in format, but this device has already "
    "signed in to this account with the new format, so nothing was sent. If "
    "the server was restored from an older backup, sign in once on its web "
    "page, or ask its administrator to set a new password."
)


class RequestManager:
    DEFAULT_TIMEOUT_SECONDS = (5, 15)

    def __init__(self, config: Config):
        self.config = config
        # True when the last login() reached the server and the server refused
        # the user name or password, as opposed to a failure to reach it.
        self.login_rejected = False
        # True when the server and this app do not share a sign-in format, or
        # when the server asked to move the account to format 2 and this
        # sign-in could not (no typed password) or would not (the account was
        # already moved) send the old digest. Trying again cannot help.
        self.login_incompatible = False
        # What the last login() reported, for messages shown later.
        self.login_message = ""

    def _verify(self):
        return requests_verify_arg(self.config)

    def _server_url(self) -> str:
        """
        The configured server URL, checked and normalised.

        Every request to the server is built from this value, never from the
        stored text, so nothing is sent to a host the URL policy did not see.
        """
        return Config.normalize_server_url(self.config.data["server_url"])

    @staticmethod
    def format_cookie(cookie: dict) -> str:
        """
        Format the cookie string for headers.
        """
        return f"JSESSIONID={cookie.get('JSESSIONID', '')};"

    @staticmethod
    def _origin(url: str) -> tuple:
        parts = urlsplit(url.strip())
        scheme = parts.scheme.lower()
        return scheme, (parts.hostname or "").lower(), parts.port or {"http": 80, "https": 443}.get(scheme)

    def _account_key(self, server_url: str) -> str:
        return server_url + "\n" + self.config.data["username"]

    def _remembered_accounts(self) -> list:
        accounts = self.config.data.get("login_format_2_accounts")
        if not isinstance(accounts, list):
            return []
        return [account for account in accounts if isinstance(account, str)]

    def _remember_format_2(self, server_url: str):
        key = self._account_key(server_url)
        accounts = [account for account in self._remembered_accounts() if account != key]
        accounts.append(key)
        self.config.data["login_format_2_accounts"] = accounts[-_REMEMBERED_ACCOUNTS_LIMIT:]

    def _post_login(self, session, login_url: str, form_data: dict):
        return session.post(
            login_url,
            data=form_data,
            verify=self._verify(),
            timeout=self.DEFAULT_TIMEOUT_SECONDS,
            allow_redirects=False,
        )

    @staticmethod
    def _asks_for_upgrade(response) -> bool:
        if response.status_code != 409:
            return False
        try:
            return response.json().get("error") == "login_upgrade_required"
        except Exception:
            return False

    def _fail(self, msg: str, *, rejected=False, incompatible=False):
        self.login_rejected = rejected
        self.login_incompatible = incompatible
        self.login_message = msg
        logging.error(msg)
        return False, msg, None

    def login(self, password: str | None = None) -> tuple[bool, str, dict]:
        """
        Sign in with login format 2 (docs/LOGIN_FORMAT_2.md).

        config.data["password"] holds the format 2 credential. password is the
        password the user has just typed, and only an interactive sign-in
        passes it: with it, an account the server still keeps in format 1 is
        moved to format 2 by sending the old SHA3-512 digest once, when the
        server asks for it. A saved credential never moves an account.
        """
        self.login_rejected = False
        self.login_incompatible = False
        self.login_message = ""
        try:
            server_url = self._server_url()
            login_url = server_url + LOGIN_URL
            session = requests.Session()

            # Redirects are never followed during login. requests would carry
            # the session cookie, and for 307/308 the password itself, to any
            # host the Location names, past the server URL policy check.
            response = session.get(
                login_url,
                verify=self._verify(),
                timeout=self.DEFAULT_TIMEOUT_SECONDS,
                allow_redirects=False,
            )

            if response.status_code != 200:
                msg = f"Failed to fetch login page: {response.status_code}"
                if response.is_redirect:
                    msg += (
                        f" (redirected to {urljoin(login_url, response.headers['Location'])}). "
                        "Use the address the server redirects to as the server URL."
                    )
                return self._fail(msg)

            soup = BeautifulSoup(response.text, "html.parser")
            csrf_input = soup.find("input", {"name": "_csrf"})
            if csrf_input is None or not csrf_input.get("value"):
                return self._fail(
                    "Login page did not contain a CSRF token. "
                    "Verify the server URL points to a ClipCascade server."
                )
            csrf_token = csrf_input["value"]

            # A server that does not announce format 2 would check the
            # credential as a format 1 digest, fail, and count a failed
            # attempt. Nothing is sent to it, and nothing weaker either.
            format_input = soup.find("input", {"name": "login_format"})
            server_format = format_input.get("value") if format_input is not None else None
            if server_format != LOGIN_FORMAT:
                if server_format and server_format.isdigit() and int(server_format) > int(LOGIN_FORMAT):
                    return self._fail(
                        f"This server uses a newer sign-in format ({server_format}). "
                        "Update ClipCascade on this device. Your password was not sent.",
                        incompatible=True,
                    )
                return self._fail(SERVER_FORMAT_TOO_OLD, incompatible=True)

            credential = self.config.data.get("password")
            if not is_login_credential(credential):
                return self._fail("No password to sign in with. Sign in again.")

            form_data = {
                "username": self.config.data["username"],
                "password": credential,
                "login_format": LOGIN_FORMAT,
                "_csrf": csrf_token,
            }
            response = self._post_login(session, login_url, form_data)
            upgraded = False
            if self._asks_for_upgrade(response):
                if password is None:
                    return self._fail(UPGRADE_NEEDS_PASSWORD, incompatible=True)
                if self._account_key(server_url) in self._remembered_accounts():
                    return self._fail(UPGRADE_REFUSED, incompatible=True)
                # The one time the old digest is sent: the server checks it
                # against the account's format 1 hash and replaces that hash.
                form_data["legacy_password"] = legacy_login_credential(password)
                response = self._post_login(session, login_url, form_data)
                upgraded = True

            if response.status_code == 426:
                return self._fail(
                    "The server refused this sign-in as coming from an older "
                    "ClipCascade version (HTTP 426).",
                    incompatible=True,
                )
            if response.is_redirect:
                # The server answers a login with a redirect: to "/" on
                # success, back to the login page on failure. Only a target on
                # the same origin is acceptable, and it is not followed.
                target = urljoin(login_url, response.headers["Location"])
                if self._origin(target) != self._origin(server_url):
                    return self._fail(
                        f"Login failed: the server redirected to another origin ({target})"
                    )
                succeeded = not urlsplit(target).path.rstrip("/").endswith(LOGIN_URL)
            else:
                succeeded = (
                    response.status_code == 200
                    and "bad credentials" not in response.text.lower()
                )
            if succeeded:
                self._remember_format_2(server_url)
                cookie = session.cookies.get_dict()
                if upgraded:
                    logging.info("The account was moved to sign-in format 2")
                logging.info(f"Login successful: {response.status_code}")
                self.login_message = "Login successful"
                return True, "Login successful", cookie
            # A redirect back to the login page, a "bad credentials" page or
            # an authentication status is the server refusing this login.
            return self._fail(
                f"Login failed: {response.status_code}",
                rejected=response.is_redirect or response.status_code in (200, 401, 403),
            )
        except Exception as e:
            return self._fail(f"An error occurred during login: {e}")

    def maxsize(self) -> int:
        try:
            response = RequestManager.get(
                url=self._server_url() + MAXSIZE_URL,
                headers={
                    "Cookie": RequestManager.format_cookie(self.config.data["cookie"])
                },
                verify=self._verify(),
            )
            if response.status_code == 200:
                # maxsize request successful
                maxsize = response.json().get("maxsize", MAX_SIZE)
                logging.info(f"Max size: {maxsize}")
                return maxsize
        except Exception as e:
            logging.error(
                f"Error fetching max size: {e}, defaulting to {MAX_SIZE} Bytes"
            )
        return MAX_SIZE

    def get_server_mode(self) -> str:
        try:
            response = RequestManager.get(
                url=self._server_url() + SERVER_MODE_URL,
                headers={
                    "Cookie": RequestManager.format_cookie(self.config.data["cookie"])
                },
                verify=self._verify(),
            )
            if response.status_code == 200:
                # server mode request successful
                server_mode = response.json().get("mode")
                logging.info(f"Server mode: {server_mode}")
                return server_mode
        except Exception as e:
            logging.error(f"Error fetching server mode: {e}")
            raise

    def get_stun_url(self) -> str:
        try:
            response = RequestManager.get(
                url=self._server_url() + STUN_URL,
                headers={
                    "Cookie": RequestManager.format_cookie(self.config.data["cookie"])
                },
                verify=self._verify(),
            )
            if response.status_code == 200:
                # stun url request successful
                stun_url = response.json().get("url")
                logging.info(f"STUN URL: {stun_url}")
                return stun_url
        except Exception as e:
            logging.error(f"Error fetching STUN URL: {e}")
            raise

    def get_metadata(self) -> dict:
        try:
            response = RequestManager.get(
                url=METADATA_URL,
                verify=True,
            )
            if response.status_code == 200:
                # metadata request successful
                return response.json()
        except Exception as e:
            logging.error(f"Error fetching metadata: {e}")
            raise

    def logout(self):
        try:
            response = RequestManager.post(
                url=self._server_url() + LOGOUT_URL,
                data={"_csrf": self.config.data["csrf_token"]},
                headers={
                    "Cookie": RequestManager.format_cookie(self.config.data["cookie"])
                },
                verify=self._verify(),
            )
            if response.status_code == 204:
                logging.info(f"Logout successful: {response.status_code}")
        except Exception as e:
            logging.error(f"Error during logout: {e}")

    def get_csrf_token(self) -> str:
        try:
            response = RequestManager.get(
                url=self._server_url() + CSRF_URL,
                headers={
                    "Cookie": RequestManager.format_cookie(self.config.data["cookie"])
                },
                verify=self._verify(),
            )

            if response.status_code == 200:
                # CSRF token request successful
                return json.loads(response.text).get("token", "")
        except Exception as e:
            logging.error(f"Error fetching CSRF token: {e}")
            return ""

    @staticmethod
    def get(url: str, headers: dict = None, verify=True, timeout=None) -> requests.Response:
        """
        A generic GET mapper for handling GET requests.
        """
        try:
            response = requests.get(
                url,
                headers=headers,
                verify=verify,
                timeout=RequestManager.DEFAULT_TIMEOUT_SECONDS if timeout is None else timeout,
                # The private/mesh HTTP policy is checked against the configured
                # server URL, not against wherever a redirect points. Following
                # one would silently carry the session to an unchecked host.
                allow_redirects=False,
            )
            response.raise_for_status()  # Will raise an HTTPError if the HTTP request returned an unsuccessful status code
            return response
        except Exception as e:
            logging.error(f"Error during GET request to {url}: {e}")
            raise

    @staticmethod
    def post(
        url: str, data: dict, headers: dict = None, verify=True
    ) -> requests.Response:
        """
        A generic POST mapper for handling POST requests.
        """
        try:
            response = requests.post(
                url,
                data=data,
                headers=headers,
                verify=verify,
                timeout=RequestManager.DEFAULT_TIMEOUT_SECONDS,
                allow_redirects=False,
            )
            response.raise_for_status()  # Will raise an HTTPError if the HTTP request returned an unsuccessful status code
            return response
        except Exception as e:
            logging.error(f"Error during POST request to {url}: {e}")
            raise
