"""Manifold Markets API wrapper for the MikhailTal-only trading bot.

This module exposes a ManifoldAPI class that encapsulates HTTP communication
with the Manifold Markets REST API, including authentication, fetching markets,
placing trades, and querying account information.
"""

from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

import requests


class ManifoldAPIError(Exception):
    """Custom exception type for Manifold API-related errors.

    Raised when an HTTP error, network error, or malformed response is
    encountered while talking to the Manifold Markets API.
    """


class ManifoldAPI:
    """High-level API client for Manifold Markets.

    This class is designed to be reusable across the bot and strategy modules.
    It handles authentication, request sending, basic retry logic, error
    handling, and JSON parsing for Manifold endpoints.

    Typical usage:
        api = ManifoldAPI(api_key="...")

        # Fetch active markets created by 'MikhailTal'
        markets = api.get_active_markets_by_creator("MikhailTal")

        # Place a YES trade
        bet = api.place_trade(
            market_id="someMarketId",
            outcome="YES",
            amount=10.0,
        )

        # Check account balance
        balance_info = api.get_account_balance()
    """

    DEFAULT_BASE_URL = "https://api.manifold.markets/v0"

    def __init__(
        self,
        api_key: Optional[str] = None,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = 10.0,
        max_retries: int = 3,
        session: Optional[requests.Session] = None,
    ) -> None:
        """Initialize the ManifoldAPI client.

        Args:
            api_key: Optional API key for authenticated requests. Can also be
                set later via :meth:`set_api_key`.
            base_url: Base URL for the Manifold API, usually
                "https://api.manifold.markets/v0".
            timeout: Per-request timeout in seconds.
            max_retries: Maximum number of retry attempts for transient
                network or 5xx errors.
            session: Optional pre-configured :class:`requests.Session`
                instance for connection pooling and HTTP configuration reuse.
        """
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout
        self._max_retries = max_retries
        self._session = session or requests.Session()

    # ------------------------------------------------------------------
    # Authentication
    # ------------------------------------------------------------------

    def set_api_key(self, api_key: str) -> None:
        """Set or update the API key used for authenticated requests.

        Args:
            api_key: The Manifold API key for the account used by the bot.

        This method does not perform any network requests by itself; it simply
        updates the in-memory API key used by subsequent authenticated calls.
        """
        self._api_key = api_key

    # ------------------------------------------------------------------
    # Public helper methods
    # ------------------------------------------------------------------

    def get_active_markets_by_creator(
        self,
        creator_username: str = "MikhailTal",
        limit: int = 500,
    ) -> List[Dict[str, Any]]:
        """Fetch all currently active (non-resolved, not closed) markets
        created by a given username, defaulting to "MikhailTal".

        This is the primary method used by the bot to discover trading
        opportunities, and it is constrained at the discovery level to only
        retrieve markets from the specified creator.

        Implementation details follow the Manifold API docs:
        1. Resolve the creator's username to a stable user ID via
           ``GET /v0/user/[username]``.
        2. Fetch markets via ``GET /v0/markets?userId=...&limit=...``.

        Args:
            creator_username: Manifold username of the market creator.
            limit: Maximum number of markets to request from the API in one
                call. The API may impose its own upper bound.

        Returns:
            A list of market objects as dictionaries, filtered to only include
            markets that appear active at the time of the call.

        Raises:
            ManifoldAPIError: If the HTTP request fails or returns an error.
        """

        # Step 1: resolve username to user ID.
        user = self.get_user(creator_username)
        user_id = user.get("id")
        if not user_id:
            raise ManifoldAPIError(
                f"User lookup for {creator_username!r} did not return an 'id' field"
            )

        # Step 2: fetch markets created by this user ID.
        params = {
            "userId": user_id,
            "limit": limit,
        }

        raw_markets = self._request(
            method="GET",
            path="/markets",
            params=params,
            requires_auth=False,
        )

        now_ms = int(time.time() * 1000)
        active_markets: List[Dict[str, Any]] = []

        for market in raw_markets:
            is_resolved = bool(market.get("isResolved"))
            close_time = market.get("closeTime")  # ms since epoch or None

            if is_resolved:
                # Already resolved; skip this market.
                continue

            if isinstance(close_time, (int, float)) and close_time <= now_ms:
                # Market is closed; skip as inactive.
                continue

            active_markets.append(market)

        return active_markets

    def get_market(self, market_id: str) -> Dict[str, Any]:
        """Fetch full details of a single market by its ID.

        Args:
            market_id: The contract/market ID on Manifold.

        Returns:
            A dictionary representing the market, as returned by Manifold.

        Raises:
            ManifoldAPIError: If the HTTP request fails or returns an error.
        """
        return self._request(
            method="GET",
            path=f"/market/{market_id}",
            requires_auth=False,
        )

    def place_trade(
        self,
        market_id: str,
        outcome: str,
        amount: float,
        limit_prob: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Place a YES or NO trade on a given market.

        Args:
            market_id: The contract ID of the market to trade on.
            outcome: The side to bet on, typically "YES" or "NO".
            amount: The stake amount in Manifold's currency units (e.g. M$).
            limit_prob: Optional limit probability (0.0–1.0) for limit
                orders. If omitted, a market order is placed at the current
                price.

        Returns:
            A dictionary representing the created bet/order, as returned by
            Manifold.

        Raises:
            ManifoldAPIError: If authentication is missing, the HTTP request
                fails, or the API returns an error response.
        """
        self._ensure_api_key()

        payload: Dict[str, Any] = {
            "contractId": market_id,
            "outcome": outcome,
            "amount": amount,
        }
        if limit_prob is not None:
            payload["limitProb"] = limit_prob

        return self._request(
            method="POST",
            path="/bet",
            json=payload,
            requires_auth=True,
        )

    def get_account_balance(self) -> Dict[str, Any]:
        """Retrieve account information for the authenticated user.

        This method queries the `/me` endpoint, which typically includes the
        current balance, total deposits, and other profile fields.

        Returns:
            A dictionary with user/account information as returned by the
            `/me` endpoint. The balance is usually available under fields
            such as ``balance`` or ``totalDeposits`` depending on Manifold's
            current schema.

        Raises:
            ManifoldAPIError: If authentication is missing, the HTTP request
                fails, or the API returns an error response.
        """
        self._ensure_api_key()

        return self._request(
            method="GET",
            path="/me",
            requires_auth=True,
        )

    def get_user(self, username: str) -> Dict[str, Any]:
        """Fetch information for an arbitrary Manifold user by username.

        Args:
            username: The Manifold username to look up.

        Returns:
            A dictionary representing the user, including fields like ``id``,
            ``name``, and ``username`` as returned by Manifold.

        Raises:
            ManifoldAPIError: If the HTTP request fails or returns an error.
        """
        return self._request(
            method="GET",
            path=f"/user/{username}",
            requires_auth=False,
        )

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _ensure_api_key(self) -> None:
        """Ensure that an API key is set before authenticated requests.

        Raises:
            ManifoldAPIError: If no API key has been configured.
        """
        if not self._api_key:
            raise ManifoldAPIError(
                "API key is required for this operation but is not set. "
                "Use ManifoldAPI.set_api_key(...) or pass api_key into the "
                "constructor."
            )

    def _request(
        self,
        method: str,
        path: str,
        params: Optional[Dict[str, Any]] = None,
        json: Optional[Dict[str, Any]] = None,
        requires_auth: bool = False,
    ) -> Any:
        """Perform an HTTP request to the Manifold API.

        This helper centralizes authentication, retry logic, and error
        handling. It always attempts to parse the response as JSON and raises
        :class:`ManifoldAPIError` for non-2xx responses.

        Args:
            method: HTTP method, e.g. "GET" or "POST".
            path: URL path relative to the API base URL, e.g. "/markets".
            params: Optional query string parameters as a dictionary.
            json: Optional JSON body for POST requests.
            requires_auth: Whether this endpoint requires authentication. If
                True, an API key must be set.

        Returns:
            The JSON-decoded response (usually a dict or list of dicts).

        Raises:
            ManifoldAPIError: If the request fails after retries or the API
                returns a non-2xx status code.
        """
        if requires_auth:
            self._ensure_api_key()

        url = f"{self._base_url}{path}"
        headers: Dict[str, str] = {"Accept": "application/json"}

        if self._api_key:
            # Attach Authorization header whenever an API key is present.
            # According to Manifold's documentation, API key auth uses the
            # "Key" scheme:
            #
            #   Authorization: Key <apiKey>
            #
            # A "Bearer" scheme is used only for JWTs and would not be valid
            # for simple API keys.
            headers["Authorization"] = f"Key {self._api_key}"

        # For JSON POST/PUT/PATCH requests, explicitly set Content-Type.
        if json is not None and method.upper() in {"POST", "PUT", "PATCH"}:
            headers["Content-Type"] = "application/json"

        attempt = 0
        last_error: Optional[Exception] = None

        while attempt <= self._max_retries:
            try:
                response = self._session.request(
                    method=method,
                    url=url,
                    params=params,
                    json=json,
                    headers=headers,
                    timeout=self._timeout,
                )
                return self._handle_response(response)
            except (requests.ConnectionError, requests.Timeout) as exc:
                # Transient network errors: retry with simple exponential
                # backoff. We deliberately keep this simple and bounded.
                last_error = exc
                attempt += 1
                if attempt > self._max_retries:
                    break
                time.sleep(2 ** (attempt - 1))
            except ManifoldAPIError:
                # For API-level errors (4xx/5xx), propagate immediately.
                raise

        raise ManifoldAPIError(
            f"Failed to communicate with Manifold API at {url} after "
            f"{self._max_retries} retries. Last error: {last_error}"
        )

    @staticmethod
    def _handle_response(response: requests.Response) -> Any:
        """Handle an HTTP response from the Manifold API.

        This method decodes JSON, checks for HTTP errors, and raises a
        descriptive :class:`ManifoldAPIError` if anything goes wrong.

        Args:
            response: The :class:`requests.Response` object returned by an
                HTTP call.

        Returns:
            The JSON-decoded body of the response.

        Raises:
            ManifoldAPIError: If the response status is not 2xx or the body
                cannot be parsed as valid JSON.
        """
        status = response.status_code
        text = response.text

        try:
            data = response.json()
        except ValueError:
            data = None

        if 200 <= status < 300:
            if data is None:
                # Some endpoints may legitimately return an empty body.
                return {}
            return data

        error_message: Optional[str] = None
        if isinstance(data, dict):
            # Manifold often uses an "error" or "message" field for details.
            error_message = (
                str(data.get("error"))
                if data.get("error") is not None
                else data.get("message")
            )

        if not error_message:
            # Fall back to a generic message including truncated body text.
            error_message = f"HTTP {status}: {text[:200]}"

        raise ManifoldAPIError(error_message)
