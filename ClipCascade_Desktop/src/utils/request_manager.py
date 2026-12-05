import json
import logging
from urllib.parse import urljoin, urlsplit

import requests
from core.constants import *
from core.config import Config
from bs4 import BeautifulSoup
from utils.ssl_helper import requests_verify_arg


class RequestManager:
    DEFAULT_TIMEOUT_SECONDS = (5, 15)

    def __init__(self, config: Config):
        self.config = config
        # True when the last login() reached the server and the server refused
        # the user name or password, as opposed to a failure to reach it.
        self.login_rejected = False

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

    def login(self) -> tuple[bool, str, dict]:
        self.login_rejected = False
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
                logging.error(msg)
                return False, msg, None

            soup = BeautifulSoup(response.text, "html.parser")
            csrf_input = soup.find("input", {"name": "_csrf"})
            if csrf_input is None or not csrf_input.get("value"):
                msg = (
                    "Login page did not contain a CSRF token. "
                    "Verify the server URL points to a ClipCascade server."
                )
                logging.error(msg)
                return False, msg, None
            csrf_token = csrf_input["value"]

            # Login with the credentials
            form_data = {
                "username": self.config.data["username"],
                "password": self.config.data["password"],
                "_csrf": csrf_token,
            }
            response = session.post(
                login_url,
                data=form_data,
                verify=self._verify(),
                timeout=self.DEFAULT_TIMEOUT_SECONDS,
                allow_redirects=False,
            )
            if response.is_redirect:
                # The server answers a login with a redirect: to "/" on
                # success, back to the login page on failure. Only a target on
                # the same origin is acceptable, and it is not followed.
                target = urljoin(login_url, response.headers["Location"])
                if self._origin(target) != self._origin(server_url):
                    msg = f"Login failed: the server redirected to another origin ({target})"
                    logging.error(msg)
                    return False, msg, None
                succeeded = not urlsplit(target).path.rstrip("/").endswith(LOGIN_URL)
            else:
                succeeded = (
                    response.status_code == 200
                    and "bad credentials" not in response.text.lower()
                )
            if succeeded:
                cookie = session.cookies.get_dict()
                logging.info(f"Login successful: {response.status_code}")
                return True, "Login successful", cookie
            # A redirect back to the login page, a "bad credentials" page or
            # an authentication status is the server refusing this login.
            self.login_rejected = (
                response.is_redirect or response.status_code in (200, 401, 403)
            )
            msg = f"Login failed: {response.status_code}"
            logging.error(msg)
            return False, msg, None
        except Exception as e:
            msg = f"An error occurred during login: {e}"
            logging.error(msg)
            return False, msg, None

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
