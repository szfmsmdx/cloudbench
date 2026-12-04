import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from aiohttp.test_utils import TestClient, TestServer

from pybench.protocols import effective_generation, request_body
from server import CloudBench, utc_now


class ReportingAPI(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        (root/'public').mkdir()
        self.cb = CloudBench(root/'data', root)
        self.client = TestClient(TestServer(self.cb.app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        self.target = dict(id='model', name='Test', base_url='http://127.0.0.1/v1/messages',
                           endpoint_url='http://127.0.0.1/v1/messages', model='model',
                           protocol='anthropic', created_at=utc_now())
        self.cb.insert('targets', self.target)

    async def create(self, dataset, **kw):
        body = dict(target_id='model', dataset_id=dataset, mode='sync', request_count=1,
                    max_input_tokens=262144, max_tokens=16, ignore_eos=True, **kw)
        desc = {'kind':dataset, 'id':dataset, 'name':'fixture'}
        with patch('pybench.web.app.dataset_entry',return_value=desc), patch('pybench.web.admission.select_for_run',return_value=[
            {'id':'fixture','index':0,'events':[{'type':'request'}]}]), patch.object(self.cb.supervisor,'execute',new=AsyncMock()):
            r = await self.client.post('/api/runs', json=body)
        return r.status, await r.json()

    async def test_agentx_rejected_and_optional_settings_reported_as_sent(self):
        status, receipt = await self.create('public:agentx')
        self.assertEqual(status, 400, receipt)
        self.assertIn('ignore_eos',receipt['error'])
        status, receipt = await self.create('public:test',chat_template_kwargs={'enable_thinking':False},
                                            api_key='must-not-be-stored')
        self.assertEqual(status,202,receipt)
        run = self.cb.read_run(receipt['id'])
        asked, sent = run['requested_config'], run['effective_config']
        self.assertNotIn('api_key',asked)
        self.assertTrue(asked['ignore_eos'])
        self.assertFalse(sent['ignore_eos'])
        self.assertEqual(sent['unsupported_options'],['ignore_eos','chat_template_kwargs'])
        self.assertEqual((sent['usage_mode'],sent['output_length_mode']),('native','natural'))
        for protocol in ('openai','anthropic'):
            target = dict(self.target,protocol=protocol)
            wire=request_body(target,asked,{'messages':[{'role':'user','content':'test'}]})
            effective=effective_generation(target,asked)
            self.assertEqual(effective['ignore_eos'],bool(wire.get('ignore_eos')))
            self.assertEqual(effective['chat_template_kwargs'],wire.get('chat_template_kwargs'))

    async def test_incremental_progress_excludes_raw_gaps_and_respects_completion_order(self):
        status, receipt = await self.create('public:test')
        self.assertEqual(status,202,receipt)
        ident = receipt['id']
        path = '/api/runs/'+ident+'/progress'
        def add(seq, tokens, status='ok'):
            self.cb.insert('samples', dict(id=str(seq),run_id=ident,seq=seq,status=status,
                started_at=utc_now(),usage_source='provider',completion_tokens=tokens,requested_output_tokens=16,
                itl_gaps_json='not read by progress'))
        for seq in range(2,48):
            add(seq,16)
        with patch.object(self.cb.store,'samples',side_effect=AssertionError('full scan')), patch('pybench.web.reports.summarize',side_effect=AssertionError('sort all gaps')):
            for i in range(130):
                self.cb.db.execute('INSERT INTO run_timeline VALUES (?,?,?)',(ident,i,json.dumps({'seq':i})))
            first=await (await self.client.get(path)).json()
            self.assertEqual(len(first['samples']),40)
            self.assertEqual(len(first['timeline']),120)
            self.assertEqual(first['summary']['output_length_matched'],46)
            self.assertNotIn('itl_gaps_json', first['samples'][0])
            add(1,None)
            add(48,0,'error')
            second=await (await self.client.get(path,params={'after_sample':first['cursors']['sample'],
                                                             'after_tick':first['cursors']['tick']})).json()
            self.assertEqual([r['seq'] for r in second['samples']],[1,48])
            self.assertEqual(second['timeline'],[])
            self.assertEqual(second['summary']['completed'],48)
            self.assertEqual(second['summary']['output_token_coverage'],46)
            self.assertIsNone(second['summary']['output_tps'])
            self.cb.active.pop(ident)
            archived=await (await self.client.get(path)).json()
            for k in ('completed','success','failed','output_token_coverage','output_length_matched','output_tps'):
                self.assertEqual(second['summary'][k],archived['summary'][k])
