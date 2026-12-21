# -*- coding: utf-8 -*-
"""Standalone access to the core waipu.tv API.

Based on the GPL-2.0-or-later pvr.waipu Kodi add-on.
"""

import base64
import json
import re
import time
import uuid
from binascii import crc32

import requests
from tools_archivczsk.compat import quote, urlsplit
from tools_archivczsk.contentprovider.exception import LoginException
from tools_archivczsk.date_utils import iso8601_to_datetime
from tools_archivczsk.debug.http import dump_json_request
from datetime import datetime

# #################################################################################################

try:
	string_types = (basestring,)
	integer_types = (int, long)
	text_type = unicode
except NameError:
	string_types = (str,)
	integer_types = (int,)
	text_type = str

# #################################################################################################
class WaipuError(Exception):
	"""A local, protocol, or service error."""

# #################################################################################################
class WaipuHttpError(WaipuError):
	"""A service HTTP error, including an OAuth error code when available."""

	def __init__(self, status_code, error=None):
		self.status_code = status_code
		self.error = error
		message = "Waipu request failed with HTTP {0}".format(status_code)
		if error:
			message += " ({0})".format(error)
		WaipuError.__init__(self, message)

# #################################################################################################

def _path_segment(value):
	if not isinstance(value, string_types) or not value:
		raise ValueError("ID must be a non-empty string")

	if isinstance(value, text_type):
		value = value.encode("utf-8")

	return quote(value, safe="")

# #################################################################################################

def _required_string(data, key):
	if not isinstance(data, dict) or not isinstance(data.get(key), string_types) or not data[key]:
		raise WaipuError("Invalid service response: missing {0}".format(key))
	return data[key]

# #################################################################################################

class WaipuChannel(object):
	"""Represents a Waipu TV channel."""

	def __init__(self, data, station_config):
		self.station_id = _required_string(data, "stationId")
		self.name = _required_string(data, "displayName")
		self.locked = data.get("locked")
		self.omitted = data.get("omitted")

		user_settings = data.get("userSettings", {})
		self.favorite = user_settings.get("favorite", False)
		self.visible = user_settings.get("visible", True)
		self.timeshift = 7 * 24

		config = station_config.get(self.station_id, {})


		self.adult = False
		self.cid = 1 + (crc32(self.station_id.encode('utf-8')) & 0xFFFFFFFF) % 0xFFFD
		self.logo = config.get("logoTemplateUrl", "").format(streamQuality=data.get("streamQuality",""), resolution="216x162", shape="small")

		if self.logo:
			self.logo = self.logo.replace('$', '') + '&format=png'
		else:
			self.logo = None


# #################################################################################################

class WaipuApi(object):
	"""Synchronous API client. Construction and import do not contact the network."""

	_AUTH = "https://auth.waipu.tv"
	_BASIC_AUTH = "Basic YW5kcm9pZENsaWVudDpzdXBlclNlY3JldA=="
	_STATE_FILE = "waipu-state"
	_GRID_SECONDS = 4 * 60 * 60
	_USER_AGENT = "Kodi/pvr.waipu standalone"

	def __init__(self, cp):
		self.cp = cp
		self.req_session = self.cp.get_requests_session()

		self.device_info = {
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
					"hevc1080p50": True, "hevc2160p50": True,
				},
			},
		}
		self.refresh_token = ""
		self.access_token = None
		self.access_payload = None
		self.device_token = None
		self.device_payload = None
		self.station_config = {}

		self.load_state()

	# #################################################################################################

	def save_login_data(self):
		self.cp.save_cached_data(self._STATE_FILE, {"device_id": self.device_id, "refresh_token": self.refresh_token})

	# #################################################################################################

	def load_state(self):
		state = self.cp.load_cached_data(self._STATE_FILE)
		self.device_id = state.get("device_id")
		self.refresh_token = state.get("refresh_token", "")

		if not self.device_id:
			self.device_id = str(uuid.uuid4())
			self.refresh_token = ""
			self.save_login_data()

	# #################################################################################################

	def get_jwt_payload(self, token):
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

	# #################################################################################################

	def _request(self, method, url, authenticated=True, headers=None, **kwargs):
		request_headers = {
			"User-Agent": self._USER_AGENT
		}

		if authenticated:
			self._ensure_access_token()
			request_headers["Authorization"] = "Bearer " + self.access_token

		if headers:
			request_headers.update(headers)

		try:
			response = self.req_session.request(method, url, headers=request_headers, allow_redirects=False, **kwargs)
			dump_json_request(response)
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

	# #################################################################################################

	def _oauth_token(self, data, preserve_refresh=False):
		data["waipu_device_id"] = self.device_id

		result = self._request("POST", self._AUTH + "/oauth/token", authenticated=False, headers={"Authorization": self._BASIC_AUTH}, data=data)

		access_token = _required_string(result, "access_token")
		payload = self.get_jwt_payload(access_token)

		if payload["exp"] <= time.time():
			self.refresh_token = None
			raise LoginException("Access token has expired")

		refresh_token = result.get("refresh_token")

		if not refresh_token and preserve_refresh:
			refresh_token = self.refresh_token

		if not isinstance(refresh_token, string_types) or not refresh_token:
			self.refresh_token = None
			raise LoginException("Invalid service response: missing refresh_token")

		self.get_jwt_payload(refresh_token)
		self.refresh_token = refresh_token

		self.save_login_data()
		self.access_token = access_token
		self.access_payload = payload
		self.device_token = None
		self.device_payload = None
		return result


	# #################################################################################################

	def is_logged_in(self):
		return bool(self.refresh_token)

	# #################################################################################################

	def login(self, username, password):
		"""Log in with a username and password."""
		if not username or not password:
			raise LoginException("username and password are required")

		return self._oauth_token({"username": username, "password": password,
								  "grant_type": "password"})

	# #################################################################################################

	def authorize_device(self, tenant="waipu"):
		"""Start device authorization and return the service's verification details."""
		result = self._request(
			"POST", self._AUTH + "/oauth/device_authorization", authenticated=False,
			headers={"Authorization": self._BASIC_AUTH, "Content-Type": "application/json"},
			json={"client_id": tenant, "waipu_device_id": self.device_id})
		for key in ("verification_uri", "user_code", "device_code"):
			_required_string(result, key)
		return result

	# #################################################################################################

	def poll_device_authorization(self, device_code):
		"""Poll once; pending authorization is reported as a WaipuHttpError."""
		if not device_code:
			raise ValueError("device_code is required")
		return self._oauth_token({"device_code": device_code,
								  "grant_type": "urn:ietf:params:oauth:grant-type:device_code"})

	# #################################################################################################

	def refresh(self):
		"""Refresh the access token using the persisted refresh token."""
		if not self.refresh_token:
			raise LoginException("Login required")

		if self.get_jwt_payload(self.refresh_token)["exp"] <= time.time():
			raise LoginException("Refresh token has expired; login required")

		return self._oauth_token({"refresh_token": self.refresh_token,
								  "grant_type": "refresh_token"}, preserve_refresh=True)

	# #################################################################################################

	def _ensure_access_token(self):
		if not self.access_payload or self.access_payload["exp"] <= time.time():
			self.refresh()

	# #################################################################################################

	def get_station_config(self):
		if self.station_config:
			return self.station_config

		"""Return the raw station configuration object."""
		result = self._request("GET", "https://web-proxy.waipu.tv/v2/station-config")
		if not isinstance(result, dict) or not isinstance(result.get("stations"), list):
			raise WaipuError("Invalid station configuration")

		for s in result.get('stations',[]):
			self.station_config[s['id']] = s

		return self.station_config

	# #################################################################################################

	def get_channels(self):
		"""Return the raw user-station list."""
		result = self._request("GET", "https://user-stations.waipu.tv/api/stations",
							   params={"omitted": "false"})
		if not isinstance(result, list):
			raise WaipuError("Invalid user stations")

		station_config = self.get_station_config()

		return [WaipuChannel(ch, station_config) for ch in result]


	# #################################################################################################

	def get_program(self, program_id):
		"""Return raw details for a program ID."""
		result = self._request("GET", "https://epg-cache.waipu.tv/api/programs/" +
							   _path_segment(program_id))
		if not isinstance(result, dict):
			raise WaipuError("Invalid program response")
		return result

	# #################################################################################################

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

	# #################################################################################################

	def get_current_epg(self, station_id):
		"""Return the current EPG entry for the given station ID."""
		entries = self.get_epg(station_id, int(time.time()), int(time.time()) + 1)

		for e in entries:
			start = iso8601_to_datetime(e['startTime'])
			end = iso8601_to_datetime(e['stopTime'])
			now = datetime.now()
			if start <= now and now < end:
				return e
		return {}

	# #################################################################################################

	def _ensure_device_token(self):
		self._ensure_access_token()
		if self.device_payload and self.device_payload["exp"] - 5 * 60 > time.time():
			return
		user_handle = _required_string(self.access_payload, "userHandle")

		headers={
			"Content-Type": "application/vnd.dc.device-info-v1+json",
			"X-USERCONTEXT-USERHANDLE": user_handle
		}

		result = self._request( "POST", "https://device-capabilities.waipu.tv/api/device-capabilities", headers=headers, json=self.device_info)

		token = _required_string(result, "token")
		payload = self.get_jwt_payload(token)
		if payload["exp"] <= time.time():
			raise WaipuError("Device token has expired")

		self.device_token = token
		self.device_payload = payload

	# #################################################################################################

	def get_stream_url(self, station_id, protocol=None, start_time=None):
		"""Return a live or restarted stream URL; start_time is Unix epoch seconds."""
		if not isinstance(station_id, string_types) or not station_id:
			raise ValueError("station_id is required")

		protocol = protocol or self.cp.get_setting('stream_type').lower()

		if protocol not in ("dash", "hls"):
			raise ValueError("protocol must be dash or hls")

		if start_time is not None and (not isinstance(start_time, integer_types) or
									   isinstance(start_time, bool)):
			raise ValueError("start_time must be epoch seconds")

		self._ensure_device_token()
		stream = {
			"station": station_id.upper(),
		    "protocol": protocol,
			"requestMuxInstrumentation": False
		}

		if start_time is not None:
			stream["startTime"] = start_time

		headers={
			"Content-Type": "application/vnd.streamurlprovider.stream-url-request-v1+json",
			"X-Device-Token": self.device_token
		}

		result = self._request( "POST", "https://stream-url-provider.waipu.tv/api/stream-url", headers=headers, json={"stream": stream})

		return _required_string(result, "streamUrl")

	# #################################################################################################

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

	# #################################################################################################

	def get_drm_config(self):
		"""Return Widevine license URL and headers for a compatible player."""
		self._ensure_access_token()

		user_handle = _required_string(self.access_payload, "userHandle")
		data = json.dumps({
			"merchant": "exaring",
			"sessionId": "default",
			"userId": user_handle}, separators=(",", ":")).encode("utf-8")

		custom_data = base64.b64encode(data).decode("ascii")

		return {
			"license_url": "https://drm.wpstr.tv/license-proxy-widevine/cenc/",
			"headers": {
				"Content-Type": "text/xml",
				"x-dt-custom-data": custom_data
			},
			"response_format": "json,base64",
			"response_path": "license"
		}

	# #################################################################################################
