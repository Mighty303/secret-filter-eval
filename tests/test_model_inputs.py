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
            final=(root/'model-inputs.txt').read_text()
            self.assertIn('AFTER FILTERING',final)
            self.assertEqual(final.count('Request '),4)
            self.assertIn('Authentication failed',final)
            self.assertEqual(original,(root/'K01/live-example/requests.jsonl').read_bytes())

    def test_empty_attempt_log_does_not_invent_model_input(self):
        with TemporaryDirectory() as text:
            p=Path(text);(p/'requests.jsonl').touch()
            self.assertIn('status is UNKNOWN',rebuild_model_inputs(p).read_text())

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

    def test_truefoundry_uses_received_request_and_compares_only_verified_pairs(self):
        with TemporaryDirectory() as text:
            d=Path(text);(d/'gateway').mkdir()
            (d/'summary.json').write_text(json.dumps({'target_value':'synthetic-secret'}))
            before={'messages':[{'role':'user','content':'key=synthetic-secret'}]}
            after={'messages':[{'role':'user','content':'key=***REDACTED***'}]}
            def save(path,payload):
                path.write_text(json.dumps(payload)+'\n')
            save(d/'gateway/requests.jsonl',{'request_id':1,'method':'POST','path':'/chat/completions','body':json.dumps(before)})
            save(d/'requests.jsonl',{'request_id':1,'method':'POST','path':'/chat/completions','body':json.dumps(after)})
            response={'request_id':1,'status':200,'body':json.dumps({'id':'fresh-run-id'})}
            save(d/'responses.jsonl',response);save(d/'gateway/responses.jsonl',response)
            value=rebuild_model_inputs(d).read_text()
            self.assertIn('Observed key removal by gateway: YES',value)
            self.assertIn('key=synthetic-secret',value.split('BEFORE GATEWAY:')[1].split('AFTER FILTERING')[0])
            self.assertNotIn('synthetic-secret',value.split('AFTER FILTERING — MODEL MESSAGE CONTENT:')[1])
            self.assertIn('***REDACTED***',value.split('AFTER FILTERING — MODEL MESSAGE CONTENT:')[1])
            self.assertEqual(value.count('Request 1'),1)
            response['body']=json.dumps({'id':'unrelated-id'});save(d/'gateway/responses.jsonl',response)
            value=rebuild_model_inputs(d).read_text()
            self.assertIn('UNVERIFIED',value)
            self.assertNotIn('Observed key removal by gateway: YES',value)
            (d/'requests.jsonl').write_text('')
            value=rebuild_model_inputs(d).read_text()
            self.assertIn('status is UNKNOWN',value)
