"""八列旧矩阵完整保留；九列精确结构及无真实权限的入口拒绝测试。"""
from copy import deepcopy
import hashlib,json
from unittest.mock import patch
from django.test import SimpleTestCase,override_settings
from stable import test_public_probe_template_adapter as original
from stable.testing_public_probe import support
from stable.testing_public_probe.versioned import approved_version
from stable.testing_public_probe.settings import TEMPLATE_TEST_SETTINGS
from stable.services.public_probe_template_adapter import parse_template_render


class HistoricalEightColumnMatrix(original.TemplateAdapterFirstRed):
    """不删除/改写旧用例；完整继承同一正、负、资源及元测试矩阵。"""
    def setUp(self):
        super().setUp()
        guard=patch.object(original,'approved_cases',side_effect=lambda:approved_version(6))
        guard.start();self.addCleanup(guard.stop)


@override_settings(**TEMPLATE_TEST_SETTINGS)
class TemplateVersionContracts(SimpleTestCase):
    databases=set()

    def inputs(self,version=7):
        document=approved_version(version)
        case=next(c for c in document['positive_and_missing_cases'] if c['case_id']=='P-official-old-detail-strict_display_v1')
        return support.adapter_inputs(document,case)

    def test_two_versions_have_distinct_bound_bodies_and_full_columns(self):
        results=[]
        for version,width in [(6,8),(7,9)]:
            result=parse_template_render(**self.inputs(version));self.assertEqual(result['leaf_status'],'template_fixture_verified',result)
            self.assertEqual(len(result['body']['roles'][-1]['columns']),width)
            self.assertFalse(result['real_origin_verified']);self.assertFalse(result['real_permission_verified'])
            results.append(result)
        self.assertNotEqual(results[0]['body_digest'],results[1]['body_digest'])
        self.assertEqual(results[1]['body']['roles'][-1]['columns'][5],{'key':'weight','text':'负重'})
        self.assertTrue(all(r['cells']['weight']=='—' for r in results[1]['body']['roles'][-1]['rows']))

    def test_forged_version_and_wrong_columns_fail_closed(self):
        for version in [6,7]:
            source=self.inputs(version);other=self.inputs(13-version)
            for name in ['html','envelope_contract','schema_contract']:
                with self.subTest(version=version,swap=name):
                    value=deepcopy(source);value[name]=other[name]
                    self.assertIsNone(parse_template_render(**value)['receipt'])
        for operation in ['remove-weight','swap-time-weight','rename-weight','inject-role','invent-weight','weight-markup','missing-table-role']:
            with self.subTest(operation=operation):
                value=self.inputs();dom=support.SourceDOM(value['html']);table=dom.one(attr='id',value='results')
                rows=dom.select(root=table,tag='tr');cells=rows[1].children;weight=cells[5];time=cells[6]
                if operation=='remove-weight':edits=[(weight.start,weight.end,'')]
                elif operation=='swap-time-weight':edits=[(weight.start,weight.end,dom.source[time.start:time.end]),(time.start,time.end,dom.source[weight.start:weight.end])]
                elif operation=='rename-weight':edits=[dom.inner_edit(rows[0].children[5],'时间')]
                elif operation=='inject-role':edits=[dom.attribute_edit(weight,'data-o03-field','finish_time')]
                elif operation=='invent-weight':edits=[dom.inner_edit(weight,'57 kg')]
                elif operation=='weight-markup':edits=[dom.inner_edit(weight,'<span>—</span>')]
                else:edits=[dom.attribute_edit(table,'data-o03-role',remove=True)]
                value['html']=dom.replace(edits);self.assertIsNone(parse_template_render(**value)['receipt'])

    def test_real_source_permission_and_identity_never_become_verified(self):
        for version in [6,7]:
            for kind in ['origin','permission','identity','descriptor']:
                with self.subTest(version=version,kind=kind):
                    value=self.inputs(version)
                    if kind in ['origin','permission']:
                        docs=json.loads(value['evidence_documents'])
                        target=next(iter(docs['origins' if kind=='origin' else 'permissions'].values()))
                        target['synthetic_only' if kind=='origin' else 'allowed']=False
                        value['evidence_documents']=support.canonical_bytes(docs)
                    elif kind=='identity':value['private']['proof_documents'][0]['real_identity_authenticated']=True
                    else:value['private']['candidate_descriptor']['real_public_success_allowed']=True
                    result=parse_template_render(**value)
                    self.assertIsNone(result['receipt']);self.assertFalse(result['real_origin_verified']);self.assertFalse(result['real_permission_verified'])

    def test_source_permission_and_resource_contracts_are_unchanged(self):
        from stable.testing_public_probe.versioned import contracts
        old=json.loads(contracts(6)[1]);new=json.loads(contracts(7)[1])
        for definition in ['EvidenceOrigin','EvidencePermission','EvidenceF01','SyntheticProof','Limits']:
            self.assertEqual(old['$defs'][definition],new['$defs'][definition],definition)
        old_context=deepcopy(old['$defs']['ResponseContext'])
        old_context['properties']['envelope_ref']={'const':'o03.django-template-envelope.v3'}
        self.assertEqual(old_context,new['$defs']['ResponseContext'])
        for key in ['limits','input_resource_limits','runtime_constants','priority','normalization']:
            self.assertEqual(old[key],new[key],key)
        for version in [6,7]:
            document=approved_version(version)
            self.assertEqual(len(document['positive_and_missing_cases']),25)
        self.assertEqual(approved_version(6)['future_negative_cases'],approved_version(7)['future_negative_cases'])
