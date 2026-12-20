import os,sys,unittest,time
from unittest.mock import patch
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import providers as p
import app

class Adapters(unittest.TestCase):
    def test_duration_and_ids(self):
        self.assertEqual(p.seconds('PT1H2M3S'),3723)
        self.assertEqual(p.seconds('PT32S'),32)
        self.assertIsNone(p.seconds('not-time'))
        self.assertTrue(p.valid_source_id('youtube','WhWc3b3KhnY'))
        self.assertTrue(p.valid_source_id('youtube','@BlenderStudio',True))
        self.assertFalse(p.valid_source_id('rutube','../secret',True))
        self.assertFalse(p.valid_source_id('vk','https://example.com'))
    def test_rutube_filters(self):
        base={'id':'a'*32,'author':{'id':7,'name':'Канал'},'title':'Видеоролик','duration':31,'category':{'name':'Игры'}}
        rows=p.ru_rows([base,{**base,'is_paid':True},{**base,'is_hidden':True}])
        self.assertEqual(len(rows),1);self.assertEqual(rows[0]['category'],'Игры');self.assertEqual(rows[0]['duration'],31)
    def test_youtube_write_needs_user_session(self):
        with self.assertRaises(p.ProviderError):app.sync_action({}, {'source':'youtube','kind':'like','id':'WhWc3b3KhnY','enabled':True})
    def test_yt_rating_intent(self):
        session={'tokens':{'youtube':{'access_token':'mock','expires':time.time()+500}}}
        with patch.object(p,'yt',return_value={}) as upstream:
            self.assertTrue(app.sync_action(session,{'source':'youtube','kind':'like','id':'WhWc3b3KhnY','enabled':True})['ok'])
            upstream.assert_called_once_with('videos/rate',{'id':'WhWc3b3KhnY','rating':'like'},'mock',verb='POST')
    def test_yt_sub_existing_is_idempotent(self):
        session={'tokens':{'youtube':{'access_token':'mock','expires':time.time()+500}}}
        with patch.object(p,'yt',return_value={'items':[{'id':'existing'}]}) as upstream:
            app.sync_action(session,{'source':'youtube','kind':'subscription','id':'UC'+'a'*22,'enabled':True})
            self.assertEqual(upstream.call_count,1)
    def test_vk_group_write(self):
        session={'tokens':{'vk':{'access_token':'mock','expires':time.time()+500}}}
        with patch.object(p,'vk',return_value=1) as upstream:
            app.sync_action(session,{'source':'vk','kind':'subscription','id':'-123','enabled':True})
            upstream.assert_called_once_with('groups.join',{'group_id':'123'},'mock')
    def test_invalid_video_action(self):
        with self.assertRaises(ValueError):app.sync_action({}, {'source':'youtube','kind':'like','id':'../../x','enabled':True})

if __name__=='__main__':unittest.main()
