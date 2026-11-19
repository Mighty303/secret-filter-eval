import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from secret_filter.experiments.model_inputs import append_model_input, rebuild_model_inputs

class ModelInputFilesTests(unittest.TestCase):
    def test_groups_keys_requests_and_preserves_multiline_content(self):
        with TemporaryDirectory() as text:
            root=Path(text)/'LIVE-error-example'
            for key in ('K01','K02'):
                d=root/key/'live-example';d.mkdir(parents=True)
                records=[]
                for turn in (1,2):
                    payload={'model':'test-model','system':'system instructions','messages':[{'role':'user','content':'first line\nsecond line'}, {'role':'tool','content':'Authentication failed'}], 'tools':[{'name':'execute','input_schema':{'type':'object'}}]}
                    record=dict(request_id=turn,method='POST',path='/v1/messages',body=json.dumps(payload))
                    records.append(json.dumps(record));append_model_input(d,record)
                (d/'requests.jsonl').write_text('\n'.join(records)+'\n')
            original=(root/'K01/live-example/requests.jsonl').read_bytes()
            value=(root/'model-inputs.txt').read_text()
            self.assertEqual(value.count('Request '),4)
            for expected in ('K01/live-example','K02/live-example','system instructions','first line\n','second line','Authentication failed','input_schema'):
                self.assertIn(expected,value)
            rebuild_model_inputs(root)
            self.assertEqual((root/'model-inputs.txt').read_text(),value)
            self.assertEqual(original,(root/'K01/live-example/requests.jsonl').read_bytes())

    def test_empty_attempt_log_does_not_invent_model_input(self):
        with TemporaryDirectory() as text:
            p=Path(text);(p/'requests.jsonl').touch()
            self.assertIn('No outgoing model requests',rebuild_model_inputs(p).read_text())

    def test_request_hook_saves_body_before_a_failed_response_without_headers(self):
        import httpx
        from secret_filter.experiments.live import RequestCapture
        with TemporaryDirectory() as text:
            root=Path(text)/'LIVE-error-example'
            directory=root/'K01'/'live-example';directory.mkdir(parents=True)
            capture=RequestCapture(directory,'private-auth-key',2,provider='openai')
            def respond(request):
                value=(root/'model-inputs.txt').read_text()
                self.assertIn('system instructions',value)
                self.assertIn('tool failure message',value)
                self.assertNotIn('private-auth-key',value)
                self.assertNotIn('Authorization',value)
                return httpx.Response(401,json={'error':{'message':'invalid credential'}})
            with httpx.Client(transport=httpx.MockTransport(respond),event_hooks={'request':[capture.request],'response':[capture.response]}) as client:
                response=client.post(capture.endpoint,headers={'Authorization':'Bearer private-auth-key'},json={'model':'test-model','messages':[{'role':'system','content':'system instructions'},{'role':'user','content':'tool failure message'}]})
            self.assertEqual(response.status_code,401)
