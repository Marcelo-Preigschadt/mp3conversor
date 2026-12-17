import json
import os
import time
import unittest
import wave
import zipfile
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient
import app

class MP3ConversorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app.app)
        cls.client.__enter__()
        cls.auth = ('lista', 'test-only-password')
        cls.env = patch.dict(os.environ, {'APP_PASSWORD': cls.auth[1]}, clear=False)
        cls.env.start()

    @classmethod
    def tearDownClass(cls):
        cls.env.stop()
        cls.client.__exit__(None, None, None)

    def wait(self, job_id):
        end = time.monotonic() + 15
        while time.monotonic() < end:
            result = self.client.get('/api/jobs/' + job_id, auth=self.auth).json()
            if result['status'] in {'done','partial','failed','cancelled'}:
                return result
            time.sleep(0.025)
        self.fail('A tarefa não terminou.')

    def test_auth_and_ui(self):
        self.assertEqual(self.client.get('/').status_code, 401)
        ui = self.client.get('/', auth=self.auth)
        self.assertEqual(ui.status_code, 200)
        self.assertIn('MP3Conversor', ui.text)
        self.assertTrue(self.client.get('/api/config', auth=self.auth).json()['unlimited_tracks'])
        self.assertEqual(self.client.post('/api/scans', auth=self.auth, json={'urls':['https://evil.example/']}).status_code, 400)

    def test_signed_launcher_session(self):
        settings={'CODESPACES':'true','CODESPACE_NAME':'test-space',
                  'CODESPACE_SHUTDOWN_TOKEN':'test-only-signed-launch-secret'}
        origin='https://test-space-8000.app.github.dev'
        client=TestClient(app.app,base_url=origin)
        with patch.dict(os.environ,settings),patch.object(app,'USED_GRANTS',{}):
            first=client.get('/')
            self.assertEqual(first.status_code,200)
            self.assertNotIn('www-authenticate',first.headers)
            self.assertIn('Validando a autorização',first.text)
            self.assertEqual(client.get('/api/config').status_code,401)
            expiration=str(int(time.time())+170)
            nonce='a'*32
            signature=app.signed_proof('launch',expiration,nonce)
            grant=f'v1.{expiration}.{nonce}.{signature}'
            self.assertEqual(client.post('/api/session',json={'grant':grant[:-1]+('0' if grant[-1]!='0' else '1')}).status_code,401)
            self.assertEqual(client.post('/api/session',json={'grant':grant},headers={'origin':'https://evil.example'}).status_code,403)
            response=client.post('/api/session',json={'grant':grant},headers={'origin':origin})
            self.assertEqual(response.status_code,200,response.text)
            self.assertIn('HttpOnly',response.headers['set-cookie'])
            self.assertIn('Secure',response.headers['set-cookie'])
            self.assertIn('SameSite=strict',response.headers['set-cookie'])
            self.assertNotIn(settings['CODESPACE_SHUTDOWN_TOKEN'],response.headers['set-cookie'])
            self.assertEqual(client.get('/api/config').status_code,200)
            self.assertIn('MP3Conversor',client.get('/').text)
            self.assertEqual(client.post('/api/session',json={'grant':grant}).status_code,401)
            expired=str(int(time.time())-5);old_nonce='b'*32
            old=f'v1.{expired}.{old_nonce}.{app.signed_proof("launch",expired,old_nonce)}'
            self.assertEqual(client.post('/api/session',json={'grant':old}).status_code,401)
            self.assertEqual(client.post('/api/scans',headers={'sec-fetch-site':'cross-site'},json={'urls':['https://www.youtube.com/watch?v=Lo2qQmj0_h4']}).status_code,403)
            client.cookies.clear()
            self.assertEqual(client.get('/api/config').status_code,401)
        client.close()

    def test_url_and_names(self):
        self.assertEqual(app.normalize('https://www.youtube.com/playlist?list=RDLo2qQmj0_h4'), 'https://www.youtube.com/watch?v=Lo2qQmj0_h4&list=RDLo2qQmj0_h4&start_radio=1')
        self.assertEqual(app.music('AC/DC - Thunderstruck (Official Video) [HD]'), ('AC/DC','Thunderstruck'))
        self.assertEqual(app.safe_name('AC/DC - Thunderstruck'), 'AC-DC - Thunderstruck')
        for bad in ['file:///etc/passwd','https://youtube.com.evil.example/watch?v=Lo2qQmj0_h4','https://evil@youtube.com/watch?v=Lo2qQmj0_h4']:
            with self.assertRaises(ValueError):app.normalize(bad)

    def test_idle_shutdown_requires_secret_and_no_active_work(self):
        from unittest.mock import MagicMock
        settings={'CODESPACES':'true','CODESPACE_NAME':'test-space','CODESPACE_SHUTDOWN_TOKEN':'test-only',
                  'CODESPACE_IDLE_MINUTES':'10'}
        response=MagicMock();response.__enter__.return_value.status=202
        with patch.dict(os.environ,settings),patch.object(app,'LAST_ACTIVITY',time.monotonic()-601),patch.object(app,'STOP_REQUESTED',False),patch.object(app,'NEXT_SHUTDOWN_ATTEMPT',0),patch.object(app,'JOBS',{'active':{'status':'running','readers':0}}),patch.object(app,'urlopen',return_value=response) as call:
            self.assertFalse(app.stop_idle_codespace())
            self.assertFalse(call.called)
            app.JOBS['active']['status']='done'
            app.JOBS['active']['readers']=1
            self.assertFalse(app.stop_idle_codespace())
            app.JOBS['active']['readers']=0
            self.assertTrue(app.stop_idle_codespace())
            self.assertEqual(call.call_args.args[0].full_url,'https://api.github.com/user/codespaces/test-space/stop')
            self.assertTrue(app.STOP_REQUESTED)
            self.assertFalse(app.stop_idle_codespace())

    def test_large_playlist_selection_real_ffmpeg_zip(self):
        entries = [{'id':f'{i:011d}','title':f'Artista - Faixa {i} (Official Video)','duration':1500 if i==699 else 2} for i in range(700)]
        selected_downloads=[]
        real_run=app.run
        def fake_run(cmd, job, seconds=None, cwd=None):
            if cmd[0]=='ffmpeg':
                return real_run(cmd,job,seconds,cwd)
            if '--flat-playlist' in cmd:
                self.assertNotIn('--playlist-end',cmd)
                return json.dumps({'title':'Lista teste','entries':entries})
            self.assertIn('--no-playlist',cmd)
            vid=cmd[-1].split('v=')[1]
            selected_downloads.append(vid)
            src=Path(cmd[cmd.index('-P')+1])/(vid+'.wav')
            with wave.open(str(src),'wb') as audio:
                audio.setnchannels(1);audio.setsampwidth(2);audio.setframerate(22050);audio.writeframes(b'\x00\x00'*22050)
            return 'FILE '+json.dumps(str(src))
        with patch.object(app,'command',return_value=['fake-yt-dlp']),patch.object(app,'run',side_effect=fake_run):
            scan=self.client.post('/api/scans',auth=self.auth,json={'urls':['https://www.youtube.com/playlist?list=PLabc'],'limit':0})
            self.assertEqual(scan.status_code,202)
            result=self.wait(scan.json()['job_id'])
            self.assertEqual(result['status'],'done',result['errors'])
            self.assertEqual(len(result['tracks']),700)
            wanted=[result['tracks'][0]['key'],result['tracks'][-1]['key']]
            model=app.DownloadInput(scan_id=result['id'],tracks=[t['key'] for t in result['tracks']])
            self.assertEqual(len(model.tracks),700)
            dl=self.client.post('/api/downloads',auth=self.auth,json={'scan_id':result['id'],'tracks':wanted,'bitrate':192})
            self.assertEqual(dl.status_code,202)
            result=self.wait(dl.json()['job_id'])
            self.assertEqual(result['status'],'done',result['errors'])
            self.assertEqual(selected_downloads,['00000000000','00000000699'])
            self.assertEqual(len(result['results']),2)
            self.assertTrue(result['zip_ready'])
            mp3=self.client.get(f"/api/jobs/{result['id']}/files/{result['results'][0]['file_id']}",auth=self.auth)
            self.assertEqual(mp3.status_code,200)
            self.assertIn(b'ID3',mp3.content[:10])
            archive=self.client.get(f"/api/jobs/{result['id']}/files/zip",auth=self.auth)
            self.assertEqual(archive.status_code,200)
            with zipfile.ZipFile(BytesIO(archive.content)) as z:
                self.assertEqual(z.namelist(),['Artista - Faixa 0.mp3','Artista - Faixa 699.mp3'])
                self.assertIsNone(z.testzip())

if __name__=='__main__':unittest.main()
