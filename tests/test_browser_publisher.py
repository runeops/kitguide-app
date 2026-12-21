from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from addon_files import StewardError
from portable_steward.publisher_browser import file_record, validate, run
from portable_steward.publishers import check_updates
from portable_steward.platform import launch
from portable_steward import publishers
from io import BytesIO
import json
import size_policy

# AW-11: an asset one byte above the declared policy cap; its metadata stays visible with a blocker.
OVERSIZED=size_policy.MAX_ARCHIVE_BYTES+1

class BrowserPublisherTests(unittest.TestCase):
    def setUp(self):
        owner = patch("portable_steward.curseforge.SHARED_BUILD", False)  # The owner build: CurseForge browser route on.
        owner.start()
        self.addCleanup(owner.stop)
    def release(self, tag, filename, size=200, digest='a'*64):
        return {'tag_name':tag,'draft':False,'prerelease':False,'assets':[{
            'id':1,'name':filename,'size':size,'state':'uploaded','digest':'sha256:'+digest,
            'browser_download_url':'https://github.com/example/addon/releases/download/'+tag+'/'+filename}]}
    def test_known_family_beyond_first_page_and_large_metadata_remain_visible(self):
        first=[self.release('core/v3.0','Core-3.0.zip')]*100
        audio=self.release('audio/v2.5.0','QuestAudioAll-2.5.0.zip',OVERSIZED,'b'*64)
        package={'source':'https://github.com/example/addon','version':'2.5.0','folders':{'QuestAudioAlliance':{}},'archive_sha256':'b'*64}
        with patch.object(publishers,'fetch',side_effect=[BytesIO(json.dumps(first).encode()),BytesIO(json.dumps([audio]).encode())]) as fetch:
            result=check_updates({'audio':package})['audio']
        self.assertEqual(fetch.call_count,2)
        self.assertEqual(result['state'],'Current')
        self.assertIn('page=2',fetch.call_args.args[0])
        row=publishers.release_assets(package['source'],[audio],False)[0]
        self.assertIn(size_policy.format_size(size_policy.MAX_ARCHIVE_BYTES),row['download_blocker'])
        self.assertFalse(publishers.publisher_asset(package['source'],row))
    def test_found_family_on_a_full_page_reads_on_and_oversized_update_explains_limit(self):
        # APP-I1: a full page is never the end of the list, even once the family is found.
        rows=[self.release('audio/v2.0','QuestAudio-2.0.zip',OVERSIZED)]*100
        package={'source':'https://github.com/example/addon','version':'1.0','folders':{'QuestAudio':{}}}
        with patch.object(publishers,'fetch',side_effect=[BytesIO(json.dumps(rows).encode()),BytesIO(b'[]')]) as fetch:
            found=publishers.releases(package['source'],packages=[package])
        self.assertEqual(fetch.call_count,2)
        with patch.object(publishers,'releases',return_value=found[:1]):
            result=check_updates({'audio':package})['audio']
        self.assertEqual(result['state'],'Choose manually')
        self.assertIn(size_policy.format_size(size_policy.MAX_ARCHIVE_BYTES),result['reason'])
    def test_repository_history_requests_are_bounded(self):
        rows=[self.release('core/v1.0','Core-1.0.zip')]*100
        package={'source':'https://github.com/example/addon','version':'1.0','folders':{'Missing':{}}}
        with patch.object(publishers,'fetch',side_effect=lambda *a,**k:BytesIO(json.dumps(rows).encode())) as fetch:
            # APP-I1: a fifth full page leaves a newer release possible, so the check is unavailable.
            with self.assertRaisesRegex(StewardError,'more releases than can be checked'):
                publishers.releases(package['source'],packages=[package])
        self.assertEqual(fetch.call_count,5)
    def page(self):
        return {'text':'Project ID\n12\nBack to Files\nFile name\nExample-2.0.zip\nFlavors\nWoW Forever\nFile ID\n22\nType\nR\nRelease\nSupported game versions\n1.60.1\nNotes','notes':'Fixes'}
    def test_exact_page_identity_channel_and_flavor(self):
        self.assertEqual(file_record(self.page(),{'key':'example','slug':'example'},12,22)['file_name'],'Example-2.0.zip')
        for page,project,file in [(self.page(),13,22),(self.page(),12,23),({'text':self.page()['text'].replace('Forever','Classic')},12,22),({'text':self.page()['text'].replace('1.60.1','1.15.7')},12,22)]:
            with self.assertRaises(StewardError): file_record(page,{'key':'example','slug':'example'},project,file)
    def test_duplicate_files_and_bad_source_rejected(self):
        job={'key':'example','slug':'example','project_id':12,'file_id':22,'name':'Example.zip','file_page':'https://www.curseforge.com/wow/addons/example/files/22'}
        validate([job],True)
        with self.assertRaises(StewardError): validate([job,job|{'key':'other'}],True)
        with self.assertRaises(StewardError): validate([job|{'file_page':'https://example.com'}],True)
    def test_no_browser_has_actionable_manual_route(self):
        with patch('portable_steward.publisher_browser.detect',return_value=[]):
            with self.assertRaisesRegex(StewardError,'Import ZIP'): run([{'key':'example','slug':'example'}],Path('.'))
    # AW-06: a challenge or denied access is a manual step for the exact file, not permission to switch browsers.
    BROWSERS=[{'name':'Microsoft Edge','family':'chromium','path':Path('msedge.exe')},{'name':'Google Chrome','family':'chromium','path':Path('chrome.exe')}]
    CHALLENGE='CurseForge requires browser verification. Open the exact release page and import its downloaded ZIP; your selection is kept.'
    FILE_PAGE='https://www.curseforge.com/wow/addons/example/files/22'
    def download_job(self):
        return {'key':'example','slug':'example','project_id':12,'file_id':22,'name':'Example-2.0.zip','file_page':self.FILE_PAGE}
    def test_challenge_stays_with_the_chosen_browser(self):
        with tempfile.TemporaryDirectory() as home,patch('portable_steward.publisher_browser.detect',return_value=self.BROWSERS),patch('portable_steward.publisher_browser.Chromium') as chromium:
            chromium.return_value.download.side_effect=StewardError(self.CHALLENGE)
            row=run([self.download_job()],Path(home),Path(home))['example']
        self.assertEqual(chromium.call_count,1);self.assertEqual(chromium.call_args.args[0]['name'],'Microsoft Edge')
        self.assertEqual(row['browser'],'Microsoft Edge');self.assertEqual(row['reason'],self.CHALLENGE)
    def test_a_call_without_a_job_session_is_its_own_session_and_closes_it(self):
        # AW-CF-S0: the harness CLIs call run() alone; that one operation opens and closes one browser.
        with tempfile.TemporaryDirectory() as home,patch('portable_steward.publisher_browser.detect',return_value=self.BROWSERS),patch('portable_steward.publisher_browser.Chromium') as chromium:
            chromium.return_value.check.return_value={'key':'example','file_id':22}
            rows=run([{'key':'example','slug':'example'},{'key':'other','slug':'other'}],Path(home))
        self.assertEqual(chromium.call_count,1);self.assertEqual(chromium.return_value.close.call_count,1)
        self.assertEqual(rows['other']['file_id'],22)
    def test_unavailable_preferred_browser_is_not_silently_replaced(self):
        with tempfile.TemporaryDirectory() as home,patch('portable_steward.publisher_browser.detect',return_value=self.BROWSERS),patch('portable_steward.publisher_browser.Chromium') as chromium:
            with self.assertRaisesRegex(StewardError,'Import ZIP'): run([self.download_job()],Path(home),Path(home),preferred='Firefox')
        chromium.assert_not_called()
    def test_denied_or_challenged_download_becomes_a_manual_step_for_the_exact_file(self):
        from addon_workflow import PublisherDownloadRequired
        from portable_steward.curseforge import BrowserPublisher
        source='https://www.curseforge.com/wow/addons/example'
        asset={'id':22,'project_id':12,'name':'Example-2.0.zip','url':self.FILE_PAGE}
        for reason in (self.CHALLENGE,'Publisher download needs interaction or timed out. Open the exact file page and import its ZIP.'):
            with self.subTest(reason=reason),tempfile.TemporaryDirectory() as home,patch('portable_steward.curseforge.run',return_value={'example':{'key':'example','reason':reason}}) as helper:
                with self.assertRaises(PublisherDownloadRequired) as raised:
                    BrowserPublisher(home).download({'source':source,'file_id':None},asset,Path(home)/'addon.zip',lambda *a,**k:None)
                self.assertEqual(str(raised.exception),reason);self.assertTrue(raised.exception.manual_download)
                helper.assert_called_once();self.assertEqual(helper.call_args.args[0][0]['file_page'],self.FILE_PAGE)
                self.assertFalse((Path(home)/'addon.zip').exists())
    def test_curseforge_file_identity_wins_over_naming(self):
        row={'source':'https://www.curseforge.com/wow/addons/example','version':'1.0','publisher_file_id':22}
        resolver=lambda *_:{'manual':False,'releases':[{'id':22,'version':'Example-1.0'}]}
        self.assertEqual(check_updates({'x':row},resolver)['x']['state'],'Current')
    def test_launch_reports_observed_process_not_command_success(self):
        from portable_steward.library import Game
        game=Game(Path('fixture/_forever_'),'1.60.1.70938')
        with patch('portable_steward.platform.Game.find',return_value=game),patch('portable_steward.platform.launcher',return_value=Path('Battle.net.exe')),patch('portable_steward.platform.subprocess.Popen') as start,patch('portable_steward.platform.running_game',side_effect=[[],[],[{'ProcessId':2}]]),patch('portable_steward.platform.time.sleep'):
            result=launch(game)
        self.assertTrue(result['observed']);self.assertFalse(result['play_invoked'])
        self.assertIn('--exec="launch WoWF"',start.call_args.args[0])
    def test_already_running_is_not_relaunched(self):
        from portable_steward.library import Game
        game=Game(Path('fixture/_forever_'),'1.60.1.70938')
        with patch('portable_steward.platform.Game.find',return_value=game),patch('portable_steward.platform.running_game',return_value=[{}]),patch('portable_steward.platform.subprocess.Popen') as start:
            self.assertTrue(launch(game)['already_running'])
        start.assert_not_called()

    # AW-13: a moved CurseForge slug is looked up only for a recorded project ID; the resolver decides.
    def test_moved_curseforge_slug_is_followed_only_for_a_recorded_project_id(self):
        from portable_steward.curseforge import BrowserPublisher
        moved={'key':'example','reason':'Publisher address changed to https://www.curseforge.com/wow/addons/renamed. Edit the publisher URL and retry.'}
        found={'key':'renamed','project_id':12,'file_id':22,'file_name':'Example-2.0.zip','url':'https://www.curseforge.com/wow/addons/renamed/files/22',
               'flavour':'Forever','game_version':'1.60.1','release_type':'release'}
        source='https://www.curseforge.com/wow/addons/example'
        package={'name':'Example','source':source,'version':'1.0','folders':{'Example':'a'*64}}
        identity={'provider':'curseforge','project_id':12,'url':source,'aliases':[]}
        def helper(queue,*a,**k):
            return {job['key']:(moved if job['slug']=='example' else found) for job in queue}
        for recorded,expected in ((None,'address changed'),(identity,None)):
            with self.subTest(recorded=bool(recorded)),tempfile.TemporaryDirectory() as home,patch('portable_steward.curseforge.run',side_effect=helper) as run:
                browser=BrowserPublisher(home)
                browser.prime({'x':package|({'provider_identity':recorded} if recorded else {})})
                self.assertTrue(all(job['project_id'] is None for call in run.call_args_list for job in call.args[0]))
                if expected:
                    with self.assertRaisesRegex(StewardError,expected): browser.resolve({'source':source,'file_id':None})
                    self.assertEqual({job['slug'] for call in run.call_args_list for job in call.args[0]},{'example'})
                else:
                    rows=browser.resolve({'source':source,'file_id':None})
                    self.assertEqual((rows[0]['url'],rows[0]['project_id']),(found['url'],12))
    def test_github_repository_id_is_read_only_when_identity_is_needed(self):
        rows=[self.release('v2.0','Addon-2.0.zip')]
        repository={'id':55,'html_url':'https://github.com/example/addon'}
        def answer(url,hosts,**h):
            return BytesIO(json.dumps(repository if url.endswith('/repos/example/addon') else rows).encode())
        legacy={'source':'https://github.com/example/addon','version':'1.0','folders':{'Addon':{}}}
        with patch.object(publishers,'fetch',side_effect=answer) as fetch:
            found=publishers.releases(legacy['source'],packages=[legacy])
        self.assertEqual((fetch.call_count,'project_id' in found[0]),(1,False))
        with patch.object(publishers,'fetch',side_effect=answer) as fetch:
            found=publishers.releases(legacy['source'])  # A pasted link: the repository's ID is read first.
        self.assertEqual((fetch.call_count,found[0]['project_id']),(2,55))
        self.assertTrue(fetch.call_args_list[0].args[0].endswith('/repos/example/addon'))
        # A release list naming another repository (a rename redirect) is decided by ID, never followed blindly.
        moved=[dict(rows[0],assets=[dict(rows[0]['assets'][0],browser_download_url='https://github.com/renamed/addon/releases/download/v2.0/Addon-2.0.zip')])]
        repository={'id':55,'html_url':'https://github.com/renamed/addon'}
        with patch.object(publishers,'fetch',side_effect=lambda url,hosts,**h:BytesIO(json.dumps(repository if url.endswith('/repos/example/addon') else moved).encode())):
            found=publishers.releases(legacy['source'],packages=[legacy])
        self.assertEqual((found[0]['project_id'],found[0]['url'].split('/releases/')[0]),(55,'https://github.com/renamed/addon'))
        with patch.object(publishers,'releases',return_value=found):
            self.assertEqual(check_updates({'x':legacy})['x']['identity'],'redirect')

if __name__=='__main__':unittest.main()
