# -*- coding: utf-8 -*-

import time
import json
from hashlib import md5

from tools_archivczsk.contentprovider.extended import ModuleContentProvider, CPModuleLiveTV, CPModuleArchive, CPModuleTemplate
from tools_archivczsk.contentprovider.provider import InfoLabels
from tools_archivczsk.date_utils import iso8601_to_datetime
from tools_archivczsk.http_handler.hls import stream_key_to_hls_url
from tools_archivczsk.http_handler.dash import stream_key_to_dash_url
from tools_archivczsk.string_utils import _I, _C, _B
from tools_archivczsk.generator.lamedb import channel_name_normalise
from .waipu import WaipuApi
from .bouquet import WaipuBouquetXmlEpgGenerator
import base64


class WaipuModuleLiveTV(CPModuleLiveTV):

	def __init__(self, content_provider):
		CPModuleLiveTV.__init__(self, content_provider)

	# #################################################################################################

	def get_live_tv_channels(self):
		self.cp.load_channel_list()

		show_epg = False #self.cp.get_setting('showliveepg')
		enable_adult = self.cp.get_setting('enable_adult')
		enable_download = self.cp.get_setting('download_live')
		cache_hours = int(self.cp.get_setting('epgcache'))
		enable_xmlepg = self.cp.get_setting('enable_xmlepg') and self.cp.get_setting('enable_userbouquet')

		# if show_epg:
		# 	# reload EPG cache if needed
		# 	ret = self.cp.waipu.loadEpgCache()

		# 	# ret == True -> there already exist cache file
		# 	if ret and enable_xmlepg:
		# 		# if there exists already cache file and xmlepg is enabled, then cache file
		# 		# is managed by bgservice, so disable epg refresh here
		# 		cache_hours = 0

		for channel in self.cp.channels:
			if not enable_adult and channel.adult:
				continue

			menu = self.cp.create_ctx_menu()
			il = InfoLabels(channel.name)

			epg = self.cp.waipu.get_current_epg(channel.station_id)

			if epg:
				il.epg_start = iso8601_to_datetime(epg.get('startTime'))
				il.epg_stop = iso8601_to_datetime(epg.get('stopTime'))
				il.epg_title = str(epg.get('title'))

			il.adult = channel.adult

			if channel.timeshift > 0:
				menu.add_media_menu_item(self._("Play from beginning"), cmd=self.get_startover_stream, channel_key=channel.station_id, epg=epg)

			self.cp.add_video(il.format_title(), epg.get('previewImage'), il(), menu=menu, download=enable_download, cmd=self.get_livetv_stream, channel_title=channel.name, station_id=channel.station_id)

#		self.cp.waipu.saveEpgCache()

	# #################################################################################################

	def get_livetv_stream(self, channel_title, station_id):
		playlist_url = self.cp.waipu.get_stream_url(station_id)
		self.cp.resolve_streams(channel_title, playlist_url, download=self.cp.get_setting('download_live'))

	# #################################################################################################

	def get_startover_stream(self, channel_key, epg):
		if epg.get('epg_id'):
			self.cp.ensure_supporter()
			self.cp.get_module(WaipuModuleArchive).get_archive_stream(epg['title'], channel_key, epg['epg_id'], int(epg['start']), int(epg['end']))

# #################################################################################################

class WaipuModuleArchive(CPModuleArchive):

	def __init__(self, content_provider):
		CPModuleArchive.__init__(self, content_provider)

	# #################################################################################################

	def get_archive_channels(self):
		self.cp.load_channel_list()
		enable_adult = self.cp.get_setting('enable_adult')

		for channel in self.cp.channels:
			if not enable_adult and channel.adult:
				continue

			if channel.timeshift > 0:
				self.add_archive_channel(channel.name, channel.station_id, channel.timeshift, img=channel.logo, info_labels={'adult': channel.adult})

	# #################################################################################################

	def get_archive_program(self, channel_id, archive_day):
		ts_from, ts_to = self.archive_day_to_datetime_range(archive_day, True)
		channel = self.cp.channels_by_key.get(channel_id)

		if not channel:
			return

		for epg in self.cp.waipu.get_epg(channel_id, ts_from, ts_to):
			il = InfoLabels(channel.name)
			il.epg_start = iso8601_to_datetime(epg.get('startTime'))
			il.epg_stop = iso8601_to_datetime(epg.get('stopTime'))
			il.epg_title = str(epg.get('title'))
			il.short_desc = epg.get('episodeTitle')
			il.genre = epg.get('genre')
			il.adult = channel.adult

			if epg.get('previewImage'):
				il.img = epg['previewImage'].format(resolution='256x256')

			self.cp.add_video(il.format_archive_title(), il.img, il(), cmd=self.get_archive_stream, archive_title=il.epg_title, program_id=epg['id'])

	# #################################################################################################

	def get_archive_stream(self, archive_title, program_id):
		playlist = self.cp.waipu.get_program_stream_url(program_id)

#		cur_time = int(time.time())
#		startover = cur_time > ts_from and cur_time < ts_to
		startover = False

		self.cp.resolve_streams(archive_title, playlist, startover=startover)

	# #################################################################################################

	def get_archive_hours(self, channel_id):
		self.cp.load_channel_list()
		channel = self.cp.channels_by_key.get(channel_id)
		return channel.timeshift if channel else None

	# #################################################################################################

	def get_channel_id_from_path(self, path):
		if path.startswith( ('playlive/', 'playlivets/',) ):
			path = path.split('/', 1)[1]
			channel_id = base64.b64decode(path.encode('utf-8')).decode("utf-8")
			channel = self.cp.channels_by_key.get(channel_id)
			return channel_id if channel and channel.timeshift else None

		return None

	# #################################################################################################

	def get_channel_id_from_sref(self, sref):
		name = channel_name_normalise(sref.getServiceName())
		channel = self.cp.channels_by_norm_name.get(name, {})

		return channel.get('key') if channel.get('timeshift') else None

	# #################################################################################################

	def get_archive_event(self, channel_id, event_start, event_end=None):
		for epg in self.cp.waipu.getArchivChannelPrograms(channel_id, event_start - 14400, (event_end or event_start) + 14400):
			if abs(epg["start"] - event_start) > 60:
#				self.cp.log_debug("Archive event %d - %d doesn't match: %s" % (epg["start"], epg["stop"], epg.get("title") or '???'))
				continue

			title = '%s - %s - %s' % (self.cp.timestamp_to_str(epg["start"]), self.cp.timestamp_to_str(epg["stop"]), _I(epg["title"]))

			info_labels = {
				'plot': epg['plot'],
				'title': epg["title"]
			}
			self.cp.add_video(title, epg['img'], info_labels, cmd=self.get_archive_stream, archive_title=str(epg["title"]), channel_key=channel_id, epg_id=epg['epg_id'], ts_from=epg['start'], ts_to=epg['stop'])
			break

# #################################################################################################

class WaipuModuleExtra(CPModuleTemplate):

	def __init__(self, content_provider):
		CPModuleTemplate.__init__(self, content_provider, content_provider._("Special section"))

	# #################################################################################################

	def add(self):
		if self.cp.get_setting('enable_extra'):
			CPModuleTemplate.add(self)

	# #################################################################################################

	def root(self, section=None):
		info_labels = {'plot': self._("Here you can show and optionaly remove/unregister unneeded devices, so you can login on another one.") }
		self.cp.add_dir(self._('Registered devices'), info_labels=info_labels, cmd=self.list_devices)
		self.cp.add_video(self._("Run EPG export to enigma or XML files"), cmd=self.export_epg)

	# #################################################################################################

	def export_epg(self):
		self.cp.bxeg.refresh_xmlepg_start(True)
		self.cp.show_info(self._("EPG export started"), noexit=True)

	# #################################################################################################

	def list_devices(self):
		self.cp.waipu.refresh_configuration(True)

		for pdev in self.cp.waipu.devices:
			title = pdev["deviceName"] + " - " + self.cp.timestamp_to_str(pdev["lastLoginTimestamp"] / 1000, format='%d.%m.%Y %H:%M') + " - " + pdev["lastLoginIpAddress"] + " - " + pdev["deviceId"]
			info_labels = { 'plot': self._('In menu you can remove device using Remove device!')}

			menu = {}
			self.cp.add_menu_item(menu, self._('Remove device!'), self.delete_device, device_id=pdev["deviceId"])
			self.cp.add_video(title, info_labels=info_labels, menu=menu, download=False)

	# #################################################################################################

	def delete_device(self, device_id):
		self.cp.waipu.device_remove(device_id)
		self.cp.add_video(_C('red', self._('Device {device} was removed!').format(device=device_id)), download=False)

# #################################################################################################

class WaipuContentProvider(ModuleContentProvider):

	def __init__(self):
		ModuleContentProvider.__init__(self)

		# list of settings used for login - used to auto call login when they change
		self.login_settings_names = ('username', 'password')

		self.waipu = self.get_nologin_helper()
		self.channels = []
		self.channels_next_load_time = 0
		self.channels_by_key = {}
		self.channels_by_norm_name = {}
		self.checksum = None

		# if not self.get_setting('deviceid'):
		# 	self.set_setting('deviceid', OrangeTV.create_device_id())

		self.bxeg = WaipuBouquetXmlEpgGenerator(self)

		self.modules = [
			WaipuModuleLiveTV(self),
			WaipuModuleArchive(self),
			WaipuModuleExtra(self)
		]

	# #################################################################################################

	def login(self, silent):
		self.waipu = self.get_nologin_helper()
		self.channels = []

		waipu = WaipuApi(self)
		if not waipu.is_logged_in():
			username = self.get_setting('username')
			password = self.get_setting('password')
			waipu.login(username, password)

		self.waipu = waipu

		return True

	# #################################################################################################

	def get_channels_checksum(self):
		ctx = md5()
		for ch in self.channels:
			ctx.update(json.dumps([ch.station_id, ch.name, ch.locked, ch.omitted, ch.favorite, ch.visible], sort_keys=True).encode('utf-8'))

		return ctx.hexdigest()

	# #################################################################################################

	def load_channel_list(self):
		act_time = int(time.time())

		if self.channels and self.channels_next_load_time > act_time:
			return

		self.channels = self.waipu.get_channels()
		self.checksum = self.get_channels_checksum()

		self.channels_by_key = {}
		self.channels_by_norm_name = {}

		for ch in self.channels:
			self.channels_by_key[ch.station_id] = ch
			self.channels_by_norm_name[channel_name_normalise(ch.name)] = ch

		# allow channels reload once a hour
		self.channels_next_load_time = act_time + 3600

	# #################################################################################################

	def get_hls_info(self, stream_key):
		resp = {
			'url': stream_key['url'],
			'bandwidth': stream_key['bandwidth'],
			'startover': stream_key.get('startover')
		}

		return resp

	# #################################################################################################

	def get_dash_info(self, stream_key):
		return self.get_hls_info(stream_key)

	# #################################################################################################

	def get_url_by_channel_key(self, channel_key):
		hls_playlists, dash_playlists = self.waipu.get_live_link(channel_key)

		if self.get_setting('stream_type') == 'HLS':
			streams = self.resolve_hls_streams('', hls_playlists)
		else:
			streams = self.resolve_dash_streams('', dash_playlists)

		for s in streams:
			return s['url']

		return None

	# #################################################################################################

	def resolve_streams(self, title, playlist_url, download=True, startover=False):

		if self.get_setting('stream_type') == 'hls':
			streams = self.resolve_hls_streams(title, playlist_url, download=download, startover=startover)
		else:
			streams = self.resolve_dash_streams(title, playlist_url, download=download, startover=startover)

		for s in streams:
			self.add_play(**s)

	# #################################################################################################

	def resolve_hls_streams(self, title, playlist_url, download=True, startover=False):
		play_settings = {
			'check_seek_borders': self.is_supporter() and startover,
			'seek_border_up': 30
		}

		ret = []
		streams = self.get_hls_streams(playlist_url, self.waipu.req_session, max_bitrate=self.get_setting('max_bitrate'))

		for p in (streams or []):
			bandwidth = int(p['bandwidth'])
			if bandwidth < 2000000:
				quality = "480p"
			elif bandwidth < 3000000:
				quality = "576p"
			elif bandwidth < 6000000:
				quality = "720p"
			else:
				quality = "1080p"

			info_labels = {
				'quality': quality,
				'bandwidth': bandwidth
			}

			if self.get_setting('hls_multiaudio') or startover:
				url = stream_key_to_hls_url(self.http_endpoint, {'url': p['playlist_url'], 'bandwidth': p['bandwidth'], 'startover': startover})
			else:
				url = p['url']

			ret.append({
				'title': title,
				'url': url,
				'info_labels': info_labels,
				'settings': play_settings,
				'download': download
			})


		return ret

	# #################################################################################################

	def resolve_dash_streams(self, title, playlist_url, download=True, startover=False):
		play_settings = {
			'check_seek_borders': self.is_supporter() and startover,
			'seek_border_up': 30
		}

		ret = []

		streams = self.get_dash_streams(playlist_url, self.waipu.req_session, max_bitrate=self.get_setting('max_bitrate'))
		for p in (streams or []):
			info_labels = {
				'bandwidth': p['bandwidth'],
				'quality': p.get('height', '720') + 'p'
			}

			url = stream_key_to_dash_url(self.http_endpoint, {'url': p['playlist_url'], 'bandwidth': p['bandwidth'], 'startover': startover})

			ret.append({
				'title': title,
				'url': url,
				'info_labels': info_labels,
				'settings': play_settings,
				'download': download
			})


		return ret

	# #################################################################################################
