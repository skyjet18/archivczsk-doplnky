# -*- coding: utf-8 -*-

from tools_archivczsk.generator.bouquet_xmlepg import BouquetXmlEpgGenerator, XmlEpgGenerator, EnigmaEpgGenerator
from tools_archivczsk.date_utils import iso8601_to_timestamp

# #################################################################################################

class WaipuXmlEpgGenerator(XmlEpgGenerator):
	def run(self, force):
		XmlEpgGenerator.run(self, force)
#		self.bxeg.cp.waipu.saveEpgCache()

class WaipuEnigmaEpgGenerator(EnigmaEpgGenerator):
	def run(self, force):
		EnigmaEpgGenerator.run(self, force)
#		self.bxeg.cp.waipu.saveEpgCache()

class WaipuBouquetXmlEpgGenerator(BouquetXmlEpgGenerator):
	def __init__(self, content_provider):
		BouquetXmlEpgGenerator.__init__(self, content_provider, login_settings_names=('username', 'password'))
		self.xmlepg_generator = WaipuXmlEpgGenerator
		self.enigmaepg_generator = WaipuEnigmaEpgGenerator

	def logged_in(self):
		return self.cp.waipu.is_logged_in()

	def get_channels_checksum(self, channel_type):
		return self.cp.checksum

	def load_channel_list(self):
		self.cp.load_channel_list()

	def get_bouquet_channels(self, channel_type=None):
		for channel in self.cp.channels:
			yield {
				'name': channel.name,
				'adult': channel.adult,
				'picon': channel.logo,
				'id': channel.cid,
				'key': str(channel.station_id),
			}

	def get_xmlepg_channels(self):
		for channel in self.cp.channels:
			yield {
				'name': channel.name,
				'id': channel.cid,
				'station_id': channel.station_id
			}

	def get_epg(self, channel, fromts, tots):
		epg = self.cp.waipu.get_epg(channel['station_id'], fromts, tots)
#		self.cp.waipu.fillChannelEpgCache(channel['id'], epg, fromts + (24 * 3600))

		for event in epg:
			yield {
				'start': iso8601_to_timestamp(event['startTime']),
				'end': iso8601_to_timestamp(event['endTime']),
				'title': event['title'],
				'desc': ' '
			}

# #################################################################################################
