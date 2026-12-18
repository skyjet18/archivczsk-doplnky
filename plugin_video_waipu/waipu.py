# -*- coding: utf-8 -*-
"""Standalone access to the core waipu.tv API.

Based on the GPL-2.0-or-later pvr.waipu Kodi add-on.
"""
from __future__ import absolute_import

import base64
import json
import os
import re
import tempfile
import time
import uuid

import requests

try:
    from urllib.parse import quote, urlsplit
except ImportError:
    from urllib import quote
    from urlparse import urlsplit

try:
    string_types = (basestring,)
    integer_types = (int, long)
    text_type = unicode
except NameError:
    string_types = (str,)
    integer_types = (int,)
    text_type = str


class WaipuError(Exception):
    """A local, protocol, or service error."""


class WaipuHttpError(WaipuError):
    """A service HTTP error, including an OAuth error code when available."""

    def __init__(self, status_code, error=None):
        self.status_code = status_code
        self.error = error
        message = "Waipu request failed with HTTP {0}".format(status_code)
        if error:
            message += " ({0})".format(error)
        WaipuError.__init__(self, message)


def _path_segment(value):
    if not isinstance(value, string_types) or not value:
        raise ValueError("ID must be a non-empty string")
    if isinstance(value, text_type):
        value = value.encode("utf-8")
    return quote(value, safe="")


def _jwt_payload(token):
    if not isinstance(token, string_types):
        raise WaipuError("Invalid token")
    parts = token.split(".")
    if len(parts) != 3:
        raise WaipuError("Invalid token")
    try:
        payload = parts[1].encode("ascii")
        payload += b"=" * (-len(payload) % 4)
        result = json.loads(base64.urlsafe_b64decode(payload).decode("utf-8"))
    except (ValueError, TypeError, UnicodeError):
        raise WaipuError("Invalid token payload")
    if (not isinstance(result, dict) or
            not isinstance(result.get("iat"), integer_types) or
            not isinstance(result.get("exp"), integer_types) or
            isinstance(result["iat"], bool) or isinstance(result["exp"], bool)):
        raise WaipuError("Invalid token timestamps")
    return result


def _required_string(data, key):
    if not isinstance(data, dict) or not isinstance(data.get(key), string_types) or not data[key]:
        raise WaipuError("Invalid service response: missing {0}".format(key))
    return data[key]


class WaipuApi(object):
    """Synchronous API client. Construction and import do not contact the network."""

    _AUTH = "https://auth.waipu.tv"
    _BASIC_AUTH = "Basic YW5kcm9pZENsaWVudDpzdXBlclNlY3JldA=="
    _STATE_FILE = "waipu-state.json"
    _GRID_SECONDS = 4 * 60 * 60
    _USER_AGENT = "Kodi/pvr.waipu standalone"

    def __init__(self, data_dir, session=None, timeout=30, device_info=None):
        if not data_dir:
            raise ValueError("data_dir is required")
        if timeout <= 0:
            raise ValueError("timeout must be positive")
        self.data_dir = data_dir
        self.session = session if session is not None else requests.Session()
        self.timeout = timeout
        self.device_info = device_info if device_info is not None else {
            "type": "receiver",
            "model": "Kodi",
            "manufacturer": "Team Kodi",
            "platform": "Kodi-pvr.waipu",
            "appVersion": "22.11.0",
            "capabilities": {
                "audio": {"aac": False},
                "video": {
                    "sdpalp25": True, "sdpalp50": True,
                    "hd720p25": True, "hd720p50": True,
                    "hd1080p25": True, "hd1080p50": True,
                    "hevc1080p50": False, "hevc2160p50": False,
                },
            },
        }
        self._access_token = None
        self._access_payload = None
        self._device_token = None
        self._device_payload = None
        self._state_path = os.path.join(data_dir, self._STATE_FILE)
        if not os.path.isdir(data_dir):
            try:
                os.makedirs(data_dir, 0o700)
            except OSError:
                if not os.path.isdir(data_dir):
                    raise
        if os.path.exists(self._state_path):
            try:
                with open(self._state_path, "r") as state_file:
                    state = json.load(state_file)
            except (ValueError, IOError, OSError):
                raise WaipuError("Cannot read Waipu state file")
            if (not isinstance(state, dict) or
                    not isinstance(state.get("device_id"), string_types) or
                    not state["device_id"] or
                    not isinstance(state.get("refresh_token"), string_types)):
                raise WaipuError("Invalid Waipu state file")
            self.device_id = state["device_id"]
            self._refresh_token = state["refresh_token"]
        else:
            self.device_id = str(uuid.uuid4())
            self._refresh_token = ""
            self._save_state("")

    def _save_state(self, refresh_token):
        path = None
        try:
            fd, path = tempfile.mkstemp(prefix=".waipu-", dir=self.data_dir)
            with os.fdopen(fd, "w") as state_file:
                json.dump({"device_id": self.device_id, "refresh_token": refresh_token},
                          state_file)
                state_file.flush()
                os.fsync(state_file.fileno())
            os.rename(path, self._state_path)
            path = None
        except (IOError, OSError):
            raise WaipuError("Cannot write Waipu state file")
        finally:
            if path is not None and os.path.exists(path):
                os.unlink(path)

    def _request(self, method, url, authenticated=True, headers=None, **kwargs):
        request_headers = {"User-Agent": self._USER_AGENT}
        if authenticated:
            self._ensure_access_token()
            request_headers["Authorization"] = "Bearer " + self._access_token
        if headers:
            request_headers.update(headers)
        try:
            response = self.session.request(method, url, headers=request_headers,
                                            timeout=self.timeout, allow_redirects=False, **kwargs)
        except requests.RequestException:
            raise WaipuError("Waipu network request failed")
        if not 200 <= response.status_code < 300:
            error = None
            try:
                body = response.json()
                if isinstance(body, dict):
                    candidate = body.get("error")
                    if (isinstance(candidate, string_types) and
                            re.match(r"^[A-Za-z0-9_]{1,80}$", candidate)):
                        error = candidate
            except ValueError:
                pass
            raise WaipuHttpError(response.status_code, error)
        try:
            return response.json()
        except ValueError:
            raise WaipuError("Invalid JSON response from Waipu")

    def _oauth_token(self, data, preserve_refresh=False):
        data["waipu_device_id"] = self.device_id
        result = self._request("POST", self._AUTH + "/oauth/token", authenticated=False,
                               headers={"Authorization": self._BASIC_AUTH}, data=data)
        access_token = _required_string(result, "access_token")
        payload = _jwt_payload(access_token)
        if payload["exp"] <= time.time():
            raise WaipuError("Access token has expired")
        refresh_token = result.get("refresh_token")
        if not refresh_token and preserve_refresh:
            refresh_token = self._refresh_token
        if not isinstance(refresh_token, string_types) or not refresh_token:
            raise WaipuError("Invalid service response: missing refresh_token")
        _jwt_payload(refresh_token)
        self._save_state(refresh_token)
        self._refresh_token = refresh_token
        self._access_token = access_token
        self._access_payload = payload
        self._device_token = None
        self._device_payload = None
        return result

    def login(self, username, password):
        """Log in with a username and password."""
        if not username or not password:
            raise ValueError("username and password are required")
        return self._oauth_token({"username": username, "password": password,
                                  "grant_type": "password"})

    def authorize_device(self, tenant="waipu"):
        """Start device authorization and return the service's verification details."""
        result = self._request(
            "POST", self._AUTH + "/oauth/device_authorization", authenticated=False,
            headers={"Authorization": self._BASIC_AUTH, "Content-Type": "application/json"},
            json={"client_id": tenant, "waipu_device_id": self.device_id})
        for key in ("verification_uri", "user_code", "device_code"):
            _required_string(result, key)
        return result

    def poll_device_authorization(self, device_code):
        """Poll once; pending authorization is reported as a WaipuHttpError."""
        if not device_code:
            raise ValueError("device_code is required")
        return self._oauth_token({"device_code": device_code,
                                  "grant_type": "urn:ietf:params:oauth:grant-type:device_code"})

    def refresh(self):
        """Refresh the access token using the persisted refresh token."""
        if not self._refresh_token:
            raise WaipuError("Login required")
        if _jwt_payload(self._refresh_token)["exp"] <= time.time():
            raise WaipuError("Refresh token has expired; login required")
        return self._oauth_token({"refresh_token": self._refresh_token,
                                  "grant_type": "refresh_token"}, preserve_refresh=True)

    def _ensure_access_token(self):
        if not self._access_payload or self._access_payload["exp"] <= time.time():
            self.refresh()

    def get_station_config(self):
        """Return the raw station configuration object."""
        result = self._request("GET", "https://web-proxy.waipu.tv/v2/station-config")
        if not isinstance(result, dict) or not isinstance(result.get("stations"), list):
            raise WaipuError("Invalid station configuration")
        return result

    def get_channels(self):
        """Return the raw user-station list."""
        result = self._request("GET", "https://user-stations.waipu.tv/api/stations",
                               params={"omitted": "false"})
        if not isinstance(result, list):
            raise WaipuError("Invalid user stations")
        return result

    def get_program(self, program_id):
        """Return raw details for a program ID."""
        result = self._request("GET", "https://epg-cache.waipu.tv/api/programs/" +
                               _path_segment(program_id))
        if not isinstance(result, dict):
            raise WaipuError("Invalid program response")
        return result

    def get_epg(self, station_id, start, end):
        """Return raw entries from each UTC grid intersecting [start, end)."""
        if (not isinstance(start, integer_types) or isinstance(start, bool) or
                not isinstance(end, integer_types) or isinstance(end, bool) or start >= end):
            raise ValueError("start and end must be epoch seconds with start < end")
        if not isinstance(station_id, string_types):
            raise ValueError("station_id must be a non-empty string")
        station = _path_segment(station_id.lower())
        grid = start - start % self._GRID_SECONDS
        entries = []
        while grid < end:
            date = time.strftime("%Y-%m-%dT%H:00:00.000Z", time.gmtime(grid))
            result = self._request("GET", "https://epg-cache.waipu.tv/api/grid/" +
                                   station + "/" + date)
            if not isinstance(result, list):
                raise WaipuError("Invalid EPG grid response")
            entries.extend(result)
            grid += self._GRID_SECONDS
        return entries

    def _ensure_device_token(self):
        self._ensure_access_token()
        if self._device_payload and self._device_payload["exp"] - 5 * 60 > time.time():
            return
        user_handle = _required_string(self._access_payload, "userHandle")
        result = self._request(
            "POST", "https://device-capabilities.waipu.tv/api/device-capabilities",
            headers={"Content-Type": "application/vnd.dc.device-info-v1+json",
                     "X-USERCONTEXT-USERHANDLE": user_handle}, json=self.device_info)
        token = _required_string(result, "token")
        payload = _jwt_payload(token)
        if payload["exp"] <= time.time():
            raise WaipuError("Device token has expired")
        self._device_token = token
        self._device_payload = payload

    def get_stream_url(self, station_id, protocol="dash", start_time=None):
        """Return a live or restarted stream URL; start_time is Unix epoch seconds."""
        if not isinstance(station_id, string_types) or not station_id:
            raise ValueError("station_id is required")
        if protocol not in ("dash", "hls"):
            raise ValueError("protocol must be dash or hls")
        if start_time is not None and (not isinstance(start_time, integer_types) or
                                       isinstance(start_time, bool)):
            raise ValueError("start_time must be epoch seconds")
        self._ensure_device_token()
        stream = {"station": station_id.upper(), "protocol": protocol,
                  "requestMuxInstrumentation": False}
        if start_time is not None:
            stream["startTime"] = start_time
        result = self._request(
            "POST", "https://stream-url-provider.waipu.tv/api/stream-url",
            headers={"Content-Type": "application/vnd.streamurlprovider.stream-url-request-v1+json",
                     "X-Device-Token": self._device_token}, json={"stream": stream})
        return _required_string(result, "streamUrl")

    def get_program_stream_url(self, program_id, protocol="dash"):
        """Return an on-demand program URL, preferring HLS when requested."""
        if protocol not in ("dash", "hls"):
            raise ValueError("protocol must be dash or hls")
        program = self.get_program(program_id)
        metadata = program.get("newTvMeta")
        source = _required_string(metadata, "source")
        parsed = urlsplit(source)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
            raise WaipuError("Invalid program source URL")
        host = parsed.hostname.lower()
        trusted = host == "waipu.tv" or host.endswith(".waipu.tv")
        tuner = self._request("GET", source, authenticated=trusted)
        player = tuner.get("player") if isinstance(tuner, dict) else None
        if protocol == "hls" and isinstance(player, dict) and player.get("hls"):
            return _required_string(player, "hls")
        return _required_string(player, "mpd")

    def get_drm_config(self):
        """Return Widevine license URL and headers for a compatible player."""
        self._ensure_access_token()
        user_handle = _required_string(self._access_payload, "userHandle")
        data = json.dumps({"merchant": "exaring", "sessionId": "default",
                           "userId": user_handle}, separators=(",", ":")).encode("utf-8")
        custom_data = base64.b64encode(data).decode("ascii")
        return {"license_url": "https://drm.wpstr.tv/license-proxy-widevine/cenc/",
                "headers": {"Content-Type": "text/xml", "x-dt-custom-data": custom_data},
                "response_format": "json,base64", "response_path": "license"}
