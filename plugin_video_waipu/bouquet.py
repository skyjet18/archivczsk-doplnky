# -*- coding: utf-8 -*-

from tools_archivczsk.generator.bouquet_xmlepg import BouquetXmlEpgGenerator, XmlEpgGenerator, EnigmaEpgGenerator

# #################################################################################################

class WaipuXmlEpgGenerator(XmlEpgGenerator):
	def run(self, force):
		XmlEpgGenerator.run(self, force)
		self.bxeg.cp.orangetv.saveEpgCache()

class WaipuEnigmaEpgGenerator(EnigmaEpgGenerator):
	def run(self, force):
		EnigmaEpgGenerator.run(self, force)
		self.bxeg.cp.waipu.saveEpgCache()

class WaipuBouquetXmlEpgGenerator(BouquetXmlEpgGenerator):
	def __init__(self, content_provider):
		BouquetXmlEpgGenerator.__init__(self, content_provider, login_settings_names=('username', 'password', 'deviceid'))
		self.xmlepg_generator = WaipuXmlEpgGenerator
		self.enigmaepg_generator = WaipuEnigmaEpgGenerator

	def logged_in(self):
		return self.cp.waipu != None

	def get_channels_checksum(self, channel_type):
		return self.cp.checksum

	def load_channel_list(self):
		self.cp.load_channel_list()

	def get_bouquet_channels(self, channel_type=None):
		for channel in self.cp.channels:
			yield {
				'name': channel['name'],
				'adult': channel['adult'],
				'picon': channel['logo'],
				'id': channel['id'],
				'key': str(channel['key']),
			}

	def get_xmlepg_channels(self):
		for channel in self.cp.channels:
			yield {
				'name': channel['name'],
				'id': channel['id'],
				'id_content': channel['key'],
			}

	def get_epg(self, channel, fromts, tots):
		epg = self.cp.waipu.getChannelEpg(channel['id_content'], fromts, tots)
		self.cp.waipu.fillChannelEpgCache(channel['id_content'], epg, fromts + (24 * 3600))

		for event in epg:
			yield {
				'start': event['startTimestamp'] / 1000,
				'end': event['endTimestamp'] / 1000,
				'title': event['name'],
				'desc': event.get('shortDescription')
			}

# #################################################################################################
