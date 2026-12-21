# -*- coding: utf-8 -*-

from tools_archivczsk import ArchivCZSKContentProvider
from .provider import WaipuContentProvider
from .http_handler import WaipuHTTPRequestHandler

# #################################################################################################

def main(addon):
	return ArchivCZSKContentProvider(WaipuContentProvider, addon, http_cls=WaipuHTTPRequestHandler)
