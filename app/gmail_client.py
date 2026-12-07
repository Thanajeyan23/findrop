"""Gmail API Client Module.

Handles OAuth 2.0 authentication, Gmail querying, message retrieval,
MIME inspection, and attachment downloading using the official Google API client.
"""

from __future__ import annotations

import base64
import logging
from pathlib import Path
import threading
from typing import Any, Sequence

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import Resource, build
from googleapiclient.errors import HttpError

from app.models import EmailAttachment

# Minimum required scope: read-only access to messages and attachments
GMAIL_SCOPES: list[str] = ["https://www.googleapis.com/auth/gmail.readonly"]


class GmailClientError(Exception):
    """Base exception for Gmail client errors."""


class GmailAuthenticationError(GmailClientError):
    """Raised when OAuth 2.0 credentials or tokens are invalid/missing."""


class GmailDownloadError(GmailClientError):
    """Raised when downloading an email attachment fails."""


class GmailClient:
    """Interacts with the Gmail REST API using OAuth 2.0."""

    def __init__(
        self,
        credentials_file: Path | str,
        token_file: Path | str,
        logger: logging.Logger | None = None,
        service: Resource | None = None,
    ) -> None:
        """Initialize the Gmail client.

        Args:
            credentials_file: Path to client_secrets JSON from Google Cloud.
            token_file: Path to stored user token JSON.
            logger: Optional logger instance.
            service: Optional pre-authenticated Resource (useful for unit tests / mocking).
        """
        self.credentials_file = Path(credentials_file).resolve()
        self.token_file = Path(token_file).resolve()
        self.logger = logger or logging.getLogger("FYEmailArchiver")
        self._service: Resource | None = service
        self._injected_service: bool = service is not None
        self._auth_lock = threading.RLock()
        self._service_token_mtime: float | None = None
        self._cached_email: str | None = None
        self._cached_email_mtime: float | None = None
        self._auth_failed_mtime: float | None = None

    def _get_token_mtime(self) -> float | None:
        """Return token file modification time, or None if it does not exist."""
        try:
            return self.token_file.stat().st_mtime
        except OSError:
            return None

    def authenticate(self, allow_interactive: bool = True) -> Resource:
        """Authenticate with Gmail using stored tokens or client credentials.

        Args:
            allow_interactive: If True, launches interactive browser OAuth flow
                when stored token is absent/invalid. If False, raises
                GmailAuthenticationError instead.

        Returns:
            Google API Gmail service Resource.

        Raises:
            GmailAuthenticationError: If credentials or tokens cannot be resolved.
        """
        with self._auth_lock:
            if self._service is not None:
                if self._injected_service:
                    return self._service
                current_mtime = self._get_token_mtime()
                if current_mtime is not None and current_mtime == self._service_token_mtime:
                    return self._service
                # Token file changed or was removed on disk; invalidate cached service
                self._service = None
                self._service_token_mtime = None
                self._cached_email = None
                self._cached_email_mtime = None

            creds: Credentials | None = None

            if self.token_file.exists():
                try:
                    creds = Credentials.from_authorized_user_file(str(self.token_file), GMAIL_SCOPES)
                except Exception as err:
                    self.logger.warning(f"Failed to load existing token file '{self.token_file}': {err}")
                    creds = None

            if creds and creds.expired and creds.refresh_token:
                try:
                    self.logger.info("Refreshing expired Gmail OAuth token...")
                    creds.refresh(Request())
                    with open(self.token_file, "w", encoding="utf-8") as token_out:
                        token_out.write(creds.to_json())
                except Exception as err:
                    self.logger.warning(f"Failed to refresh OAuth token: {err}")
                    creds = None

            if not creds or not creds.valid:
                if not allow_interactive:
                    raise GmailAuthenticationError(
                        f"Saved OAuth token at '{self.token_file}' is missing or invalid. "
                        "Run 'python -m app.main --auth-gmail' to complete authentication."
                    )

                if not self.credentials_file.exists():
                    raise GmailAuthenticationError(
                        f"OAuth credentials file not found at '{self.credentials_file}'. "
                        f"Place the client secrets JSON from Google Cloud at this location."
                    )

                try:
                    self.logger.info("Initiating local OAuth 2.0 authorization flow...")
                    flow = InstalledAppFlow.from_client_secrets_file(
                        str(self.credentials_file),
                        GMAIL_SCOPES,
                    )
                    creds = flow.run_local_server(port=0)

                    self.token_file.parent.mkdir(parents=True, exist_ok=True)
                    with open(self.token_file, "w", encoding="utf-8") as token_out:
                        token_out.write(creds.to_json())
                    self.logger.info(f"OAuth token successfully saved to '{self.token_file}'.")
                except Exception as err:
                    raise GmailAuthenticationError(
                        f"Failed to complete OAuth 2.0 authorization: {err}"
                    ) from err

            try:
                self._service = build("gmail", "v1", credentials=creds, cache_discovery=False)
                self._service_token_mtime = self._get_token_mtime()
                self._auth_failed_mtime = None
                self._cached_email = None
                self._cached_email_mtime = None
                return self._service
            except Exception as err:
                raise GmailAuthenticationError(f"Failed to build Gmail service client: {err}") from err

    @property
    def service(self) -> Resource:
        """Return the active Gmail service Resource, authenticating if necessary."""
        return self.authenticate(allow_interactive=False)

    def check_connection(self) -> dict[str, Any]:
        """Verify Gmail API connectivity using only the saved OAuth token.

        Loads the saved token from token_file (refreshing if expired) and makes
        a single users.getProfile(userId='me') request. Does NOT trigger
        interactive browser authorization, search messages, or download attachments.

        Returns:
            Dictionary containing user profile (e.g. emailAddress, messagesTotal).

        Raises:
            GmailAuthenticationError: If token file is missing or invalid.
            GmailClientError: If Gmail API request fails.
        """
        self.authenticate(allow_interactive=False)

        try:
            profile = self.service.users().getProfile(userId="me").execute()
            if not isinstance(profile, dict) or "emailAddress" not in profile:
                raise GmailClientError("Invalid profile response returned by Gmail API.")
            return profile
        except GmailAuthenticationError:
            raise
        except HttpError as err:
            self.logger.error(f"Gmail API HTTP error during connection check: {err}")
            raise GmailClientError(f"Gmail API request failed (HTTP {err.resp.status}): {err.reason}") from err
        except Exception as err:
            self.logger.error(f"Error during Gmail connection check: {err}")
            raise GmailClientError(f"Gmail connection check failed: {err}") from err

    def get_user_profile(self) -> dict[str, Any]:
        """Retrieve the connected Gmail account profile (emailAddress, messagesTotal, etc.)."""
        try:
            profile = self.service.users().getProfile(userId="me").execute()
            return profile
        except Exception as err:
            self.logger.warning(f"Could not retrieve Gmail user profile: {err}")
            return {}

    def get_connected_email(self) -> str | None:
        """Return the email address of the authenticated Gmail account, or None if unauthenticated."""
        with self._auth_lock:
            current_mtime = self._get_token_mtime()
            if current_mtime is None:
                if not self._injected_service:
                    self._service = None
                    self._service_token_mtime = None
                self._cached_email = None
                self._cached_email_mtime = None
                self._auth_failed_mtime = None
                return None

            if self._cached_email is not None and self._cached_email_mtime == current_mtime:
                return self._cached_email

            if self._auth_failed_mtime == current_mtime:
                return None

            try:
                profile = self.get_user_profile()
                email = profile.get("emailAddress") if isinstance(profile, dict) else None
                if email:
                    self._cached_email = email
                    self._cached_email_mtime = self._get_token_mtime() or current_mtime
                    self._auth_failed_mtime = None
                    return email
                self._auth_failed_mtime = current_mtime
                self._cached_email = None
                return None
            except Exception:
                self._auth_failed_mtime = current_mtime
                self._cached_email = None
                return None

    def search_messages_with_metadata(
        self,
        query: str = "has:attachment filename:xlsx",
        max_results: int = 50,
    ) -> tuple[list[str], bool, int | None]:
        """Search Gmail for message IDs matching the query and return pagination info.

        Args:
            query: Gmail search query string.
            max_results: Maximum messages to retrieve.

        Returns:
            Tuple of (list_of_message_ids, has_more_results, result_size_estimate).
        """
        try:
            response = self.service.users().messages().list(
                userId="me",
                q=query,
                maxResults=max_results,
            ).execute()

            messages = response.get("messages", [])
            message_ids = [m["id"] for m in messages if "id" in m]
            has_next_page = bool(response.get("nextPageToken"))
            estimate = response.get("resultSizeEstimate")
            self.logger.info(
                f"Gmail search query '{query}' matched {len(message_ids)} message(s) "
                f"(hasNextPage={has_next_page}, estimate={estimate})."
            )
            return message_ids, has_next_page, estimate
        except GmailAuthenticationError:
            raise
        except HttpError as err:
            self.logger.error(f"Gmail API HTTP error during search query: {err}")
            raise GmailClientError(f"Gmail search failed: {err}") from err
        except Exception as err:
            self.logger.error(f"Unexpected error during Gmail search query: {err}")
            raise GmailClientError(f"Gmail search failed: {err}") from err

    def search_messages(self, query: str = "has:attachment filename:xlsx", max_results: int = 50) -> list[str]:
        """Search Gmail for message IDs matching the query.

        Args:
            query: Gmail search query string (e.g. 'has:attachment filename:xlsx').
            max_results: Maximum messages to retrieve.

        Returns:
            List of Gmail message IDs.
        """
        ids, _, _ = self.search_messages_with_metadata(query=query, max_results=max_results)
        return ids

    def diagnostic_search_messages(
        self,
        query: str,
        max_total: int = 100,
        page_size: int = 100,
    ) -> dict[str, Any]:
        """Query Gmail messages with pagination up to max_total for diagnostic comparisons.

        Args:
            query: Gmail search query string.
            max_total: Maximum message IDs to collect across pages (safety limit).
            page_size: Maximum messages to request per API page (max 500).

        Returns:
            Dict containing:
                - 'query': query string
                - 'message_ids': list of message IDs found
                - 'count': total message IDs collected
                - 'has_more': boolean indicating if additional pages/messages exist
                - 'pages_fetched': integer count of API calls made
                - 'result_size_estimate': estimated result count from first page response
        """
        message_ids: list[str] = []
        page_token: str | None = None
        pages_fetched: int = 0
        has_more: bool = False
        estimate: int | None = None

        try:
            while len(message_ids) < max_total:
                batch_size = min(page_size, max_total - len(message_ids))
                request_kwargs: dict[str, Any] = {
                    "userId": "me",
                    "q": query,
                    "maxResults": min(500, max(1, batch_size)),
                }
                if page_token:
                    request_kwargs["pageToken"] = page_token

                response = self.service.users().messages().list(**request_kwargs).execute()
                pages_fetched += 1

                if estimate is None:
                    estimate = response.get("resultSizeEstimate")

                messages = response.get("messages", [])
                for m in messages:
                    if "id" in m and len(message_ids) < max_total:
                        message_ids.append(m["id"])

                page_token = response.get("nextPageToken")
                if not page_token:
                    has_more = False
                    break
                if len(message_ids) >= max_total:
                    has_more = True
                    break

            return {
                "query": query,
                "message_ids": message_ids,
                "count": len(message_ids),
                "has_more": has_more,
                "pages_fetched": pages_fetched,
                "result_size_estimate": estimate,
            }
        except GmailAuthenticationError:
            raise
        except HttpError as err:
            self.logger.error(f"Gmail API HTTP error during diagnostic search query: {err}")
            raise GmailClientError(f"Diagnostic search query failed: {err}") from err
        except Exception as err:
            self.logger.error(f"Unexpected error during diagnostic search query: {err}")
            raise GmailClientError(f"Diagnostic search query failed: {err}") from err

    def get_message_metadata(self, message_id: str) -> dict[str, Any]:
        """Retrieve full details of a specific message.

        Args:
            message_id: Gmail message ID.

        Returns:
            Raw message dictionary from Gmail API.
        """
        try:
            msg = self.service.users().messages().get(
                userId="me",
                id=message_id,
                format="full",
            ).execute()
            return msg
        except GmailAuthenticationError:
            raise
        except Exception as err:
            raise GmailClientError(f"Failed to retrieve message '{message_id}': {err}") from err

    @staticmethod
    def extract_xlsx_attachments(
        message_data: dict[str, Any],
        allowed_extensions: Sequence[str] = (".xlsx",),
    ) -> list[EmailAttachment]:
        """Inspect MIME payload parts and extract only qualifying .xlsx attachments.

        Strictly accepts:
            - .xlsx
            - .XLSX (case-insensitive)

        Strictly rejects:
            - .xls, .xlsm, .xlsb, .pdf, .csv, .doc, images, etc.

        Args:
            message_data: Raw message dictionary from Gmail API.
            allowed_extensions: Sequence of allowed file extensions (default: ('.xlsx',)).

        Returns:
            List of EmailAttachment descriptors for qualifying .xlsx files.
        """
        msg_id = message_data.get("id", "")
        payload = message_data.get("payload", {})
        attachments: list[EmailAttachment] = []

        # Normalize allowed extensions to lowercase with leading dot
        norm_exts = tuple(
            ext.lower() if ext.startswith(".") else f".{ext.lower()}"
            for ext in allowed_extensions
        )

        def _walk_parts(parts: list[dict[str, Any]]) -> None:
            for part in parts:
                filename = part.get("filename", "")
                body = part.get("body", {})
                att_id = body.get("attachmentId")

                if filename and att_id:
                    clean_fn = filename.strip()
                    # Case-insensitive check: only allowed extensions (e.g. .xlsx)
                    if clean_fn.lower().endswith(norm_exts):
                        size = int(body.get("size", 0))
                        mime_type = part.get("mimeType", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
                        attachments.append(
                            EmailAttachment(
                                message_id=msg_id,
                                attachment_id=att_id,
                                filename=clean_fn,
                                size_bytes=size,
                                mime_type=mime_type,
                            )
                        )

                # Recursively inspect multipart payloads
                sub_parts = part.get("parts", [])
                if sub_parts:
                    _walk_parts(sub_parts)

        # Check top-level parts
        top_parts = payload.get("parts", [])
        if top_parts:
            _walk_parts(top_parts)
        else:
            # Single-part payload with attachment
            single_fn = payload.get("filename", "")
            single_body = payload.get("body", {})
            single_att_id = single_body.get("attachmentId")
            if single_fn and single_att_id:
                clean_single_fn = single_fn.strip()
                if clean_single_fn.lower().endswith(norm_exts):
                    attachments.append(
                        EmailAttachment(
                            message_id=msg_id,
                            attachment_id=single_att_id,
                            filename=clean_single_fn,
                            size_bytes=int(single_body.get("size", 0)),
                        )
                    )

        return attachments

    def download_attachment_bytes(self, message_id: str, attachment_id: str) -> bytes:
        """Download and base64-decode raw bytes for an attachment.

        Args:
            message_id: Gmail message ID.
            attachment_id: Gmail attachment ID.

        Returns:
            Raw decoded binary content of the attachment.

        Raises:
            GmailDownloadError: If download fails or data is missing.
        """
        try:
            att_data = self.service.users().messages().attachments().get(
                userId="me",
                messageId=message_id,
                id=attachment_id,
            ).execute()

            encoded_data = att_data.get("data")
            if not encoded_data:
                raise GmailDownloadError(
                    f"Empty attachment payload returned for message '{message_id}', attachment '{attachment_id}'."
                )

            # Gmail uses URL-safe base64 encoding without padding
            decoded_bytes = base64.urlsafe_b64decode(encoded_data.encode("UTF-8"))
            return decoded_bytes
        except (GmailAuthenticationError, GmailDownloadError):
            raise
        except Exception as err:
            raise GmailDownloadError(
                f"Failed to download attachment '{attachment_id}' for message '{message_id}': {err}"
            ) from err
