"""Chromium download protocol validation without network or browser profiles."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from addon_files import StewardError
from portable_steward.publisher_browser import Chromium

class ChromiumDownloadTests(unittest.TestCase):
    def test_moved_project_reports_editable_canonical_url(self):
        browser=Chromium.__new__(Chromium);browser.documents=[]
        browser.call=Mock(return_value={'result':{'value':{'url':'https://www.curseforge.com/wow/addons/new-name/files/all?version=1.60.1','text':'Project ID 12'}}})
        with patch('portable_steward.publisher_browser.time.sleep'):
            with self.assertRaisesRegex(StewardError,'https://www.curseforge.com/wow/addons/new-name. Edit'):
                browser.page('https://www.curseforge.com/wow/addons/old-name/files/all?version=1.60.1')
    def run_download(self, host='mediafilez.forgecdn.net', filename='Example-2.0.zip'):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as temporary:
            directory=Path(temporary);guid='01234567-1234-1234-1234-012345678901';(directory/guid).write_bytes(b'archive')
            browser=Chromium.__new__(Chromium);browser.events=[];browser.documents=[]
            browser.closed=False;browser.process=Mock(**{'poll.return_value':None})
            browser.page=Mock(return_value={'text':'Project ID\n12\nBack to Files\nFile name\nExample-2.0.zip\nFlavors\nWoW Forever\nFile ID\n22\nType\nR\nRelease\nSupported game versions\n1.60.1\nNotes'})
            def call(method, params=None, **kwargs):
                if method=='Page.getFrameTree':return {'frameTree':{'frame':{'id':'selected-tab'}}}
                if method=='Browser.getVersion':browser.events.extend([
                    {'method':'Browser.downloadWillBegin','params':{'guid':guid,'frameId':'selected-tab','url':f'https://{host}/files/0/22/Example-2.0.zip','suggestedFilename':filename}},
                    {'method':'Browser.downloadProgress','params':{'guid':guid,'receivedBytes':7,'totalBytes':7,'state':'completed'}}])
                return {}
            browser.call=Mock(side_effect=call);progress=Mock()
            result=browser.download({'key':'example','slug':'example','project_id':12,'file_id':22,'name':'Example-2.0.zip','file_page':'https://www.curseforge.com/wow/addons/example/files/22'},directory,progress)
            self.assertEqual((directory/'Example-2.0.zip').read_bytes(),b'archive')
            self.assertEqual(result['file_id'],22)
            self.assertEqual(progress.call_args.kwargs['bytes_done'],7)
    def test_exact_bound_download_and_measured_progress(self):self.run_download()
    def test_reject_unrelated_origin_or_filename(self):
        with self.assertRaises(StewardError):self.run_download(host='unrelated.example')
        with self.assertRaises(StewardError):self.run_download(filename='Different.zip')

if __name__=='__main__':unittest.main()
