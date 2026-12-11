"""Version-bound local review over original content, media and business receipts."""
import json
import time
from decimal import Decimal, InvalidOperation
from business_workflows.evidence import recheck as recheck_draft
from delivery_intents import DeliveryIntents, request_fingerprint
from research import canonical, digest

REQUIREMENTS={'facts':'商品事实与引用已核对','translation':'翻译与中文字段已校对',
              'media_rights':'素材对应关系与使用权资料已核对','platform_rules':'平台及类目规则资料已人工核对'}
READ_ONLY = {'commerce_workspace_delivery_operation_get'}


def checklist(value):
    if type(value) is not dict or set(value)!=set(REQUIREMENTS):raise ValueError('workspace_delivery_invalid_checks')
    out={}
    for key,row in value.items():
        if type(row) is not dict or set(row)-{'status','source_ref','note'} or row.get('status') not in ('pending','confirmed','rejected'):
            raise ValueError('workspace_delivery_invalid_checks')
        source=row.get('source_ref','');note=row.get('note','')
        if type(source) is not str or len(source)>500 or type(note) is not str or len(note)>1000 or (row['status']=='confirmed' and not source.strip()):
            raise ValueError('workspace_delivery_evidence_required')
        out[key]={'status':row['status'],'source_ref':source,'note':note}
    return out


class DeliveryReview:
    def __init__(self, workspace):
        self.workspace=workspace;self.org=workspace.org;self.core=workspace.core;self.business=workspace.service.business
        self.intents = DeliveryIntents(self.core)

    def from_snapshot(self,snapshot):
        cid=snapshot['case']['id'];draft=next(iter(snapshot['content_drafts']),None)
        stages={s['id']:s for s in snapshot['stages']};calculation=snapshot['calculation']
        price_matches=False
        if draft and calculation['status']=='CALCULATED' and not calculation['stale']:
            fields=draft['draft']['content']['fields']
            try:price_matches=fields.get('currency')==calculation.get('currency') and Decimal(str(fields.get('price')))==Decimal(str(calculation['price']))
            except (InvalidOperation,TypeError,KeyError):pass
        checks=[dict(id='content',label='内容字段、引用与当前来源',passed=bool(draft and draft['preflight']['ready_for_local_review'])),
                dict(id='translation',label='原文、译文与工作项范围',passed=stages['S5']['status']=='PASS'),
                dict(id='images',label='原图片交付文件、哈希及版本',passed=stages['S4']['status']=='PASS'),
                dict(id='cost',label='同币种贡献与草稿售价',
                     passed=stages['S2']['status']=='PASS' and snapshot['cost_handoff_current'] and price_matches)]
        binding=dict(source_sha256=snapshot['source_sha256'],draft_id=draft['id'] if draft else None,
                     draft_sha256=draft['draft']['draft_sha256'] if draft else None,checks=checks)
        package_sha=digest(canonical(binding));latest=self.org.artifact(cid,'delivery_review')
        current=bool(latest and latest['intact'] and latest['payload']['package_sha256']==package_sha)
        manual=latest['payload']['checks'] if current else {k:dict(status='pending',source_ref='',note='') for k in REQUIREMENTS}
        ready=all(r['passed'] for r in checks) and all(r['status']=='confirmed' for r in manual.values())
        status='ready_for_local_review' if ready else 'needs_inputs'
        if latest and not current:status='stale'
        elif current and latest['payload']['decision']=='rejected':status='rejected'
        elif current and latest['payload']['decision']=='reviewed':
            receipt=next((r for r in draft['receipts'] if r['id']==latest['payload'].get('receipt_id')),None) if draft else None
            status='local_review_recorded' if ready and receipt and receipt['expires_at']>time.time() and draft['receipts'][-1]['id']==receipt['id'] else 'review_expired_or_superseded'
        return dict(case_id=cid,source_sha256=snapshot['source_sha256'],package_sha256=package_sha,
                    draft_id=binding['draft_id'],status=status,requirements=REQUIREMENTS,
                    automatic_checks=checks,checks=manual,latest=latest,
                    professional_gate=stages['S6']['status'],professional_gate_policy='owner_attested_not_independently_verified',platform_rules_verified=False,
                    approval_scope='local_delivery_review_only',external_execution_allowed=False)

    def get(self, case_id, include_history=False, include_pending=False):
        view = self.workspace.get(case_id)['delivery_review']
        if include_pending:
            with self.core.db() as db:
                view['pending_request'] = self.intents.pending(db, case_id)
        if include_history:
            with self.core.db() as db:
                rows = db.execute('''SELECT id,payload,sha,created FROM org_artifacts
                                     WHERE case_id=? AND kind='delivery_review' ORDER BY created DESC,id DESC''',
                                  (case_id,)).fetchall()
            view['history'] = [self._history_entry(row) for row in rows]
        return view

    @staticmethod
    def _history_entry(row):
        ident, raw, sha, created = row
        if digest(raw) != sha:
            return dict(id=ident,created_at=created,decision='unavailable',package_sha256='',archived=False)
        payload = json.loads(raw)
        return dict(id=ident, created_at=created, decision=payload['decision'],
                    package_sha256=payload['package_sha256'],
                    archived=payload.get('archive',{}).get('schema')==1)

    def operation_get(self, case_id, idempotency_key):
        self.org.case(case_id)
        self._validate_key(idempotency_key)
        with self.core.db() as db:
            row = self._original(db, case_id, idempotency_key)
        if not row:
            return dict(status='not_found',case_id=case_id,external_execution_allowed=False)
        ident, raw, sha = row
        payload = json.loads(raw)
        return dict(status='saved',case_id=case_id,id=ident,sha256=sha,decision=payload['decision'],
                    package_sha256=payload['package_sha256'],receipt_id=payload['receipt_id'],external_execution_allowed=False)

    @staticmethod
    def _validate_key(key):
        if type(key) is not str or not 1 <= len(key) <= 160:
            raise ValueError('invalid_idempotency_key')

    @staticmethod
    def _original(db, case_id, key):
        row = db.execute("SELECT id,payload,sha FROM org_artifacts WHERE case_id=? AND kind='delivery_review' AND idem=?",
                         (case_id,key)).fetchone()
        if row and digest(row[1]) != row[2]:
            raise ValueError('workspace_delivery_archive_integrity')
        return row

    def operation_close(self, case_id, idempotency_key, resolution):
        self._validate_key(idempotency_key)
        if resolution not in ('acknowledge','discard_unsaved'):
            raise ValueError('workspace_delivery_invalid_resolution')
        with self.core.atomic() as db:
            self.org.case(case_id)
            original = self._original(db,case_id,idempotency_key)
            status = self.intents.close(db,case_id,idempotency_key,resolution,saved=bool(original))
        return dict(status=status,case_id=case_id,external_execution_allowed=False)

    def _review_snapshot(self, request):
        case_id = request['case_id']
        self.workspace.guard(case_id,request['expected_source_sha256'])
        snapshot = self.workspace.get(case_id)
        view = snapshot['delivery_review']; head = view['latest']
        if view['package_sha256'] != request['expected_package_sha256']:
            raise ValueError('workspace_delivery_package_changed')
        if (head['sha256'] if head else '') != request['expected_review_sha256']:
            raise ValueError('workspace_delivery_review_conflict')
        if request['decision']=='reviewed' and (not all(r['passed'] for r in view['automatic_checks'])
                                                or not all(r['status']=='confirmed' for r in request['checks'].values())):
            raise ValueError('workspace_delivery_incomplete')
        if request['decision']!='save' and not view['draft_id']:
            raise ValueError('workspace_delivery_draft_required')
        return snapshot

    def _replay(self, db, case_id, key, request_sha):
        row=self._original(db,case_id,key)
        if not row:
            return None
        if json.loads(row[1])['request_sha256'] != request_sha:
            raise ValueError('organization_idempotency_conflict')
        return dict(id=row[0],sha256=row[2],reused=True,external_execution_allowed=False)

    def record(self,case_id,expected_package_sha256,expected_source_sha256,expected_review_sha256,checks,decision,confirmed,idempotency_key,recoverable=False):
        checks=checklist(checks)
        if decision not in ('save','reviewed','rejected') or (decision!='save' and confirmed is not True):raise ValueError('workspace_delivery_confirmation_required')
        self._validate_key(idempotency_key)
        request=dict(case_id=case_id,idempotency_key=idempotency_key,expected_package_sha256=expected_package_sha256,
                     expected_source_sha256=expected_source_sha256,expected_review_sha256=expected_review_sha256,
                     checks=checks,decision=decision,confirmed=confirmed,recoverable=recoverable)
        request_sha=request_fingerprint(request)
        if recoverable:
            # Commit the request before the review transaction. A restarted host can recover either phase.
            with self.core.atomic() as db:
                self.org.case(case_id)
                prior=self._replay(db,case_id,idempotency_key,request_sha)
                if prior:return prior
                if not self.intents.guard(db,case_id,idempotency_key,request_sha):
                    self._review_snapshot(request)
                    self.intents.open(db,request,request_sha)
        return self._record_review(request,request_sha)

    def _record_review(self, request, request_sha):
        case_id=request['case_id'];idempotency_key=request['idempotency_key'];decision=request['decision']
        with self.core.atomic() as db:
            self.org.case(case_id)
            prior=self._replay(db,case_id,idempotency_key,request_sha)
            if prior:return prior
            self.intents.guard(db,case_id,idempotency_key,request_sha,required=request['recoverable'])
            snapshot=self._review_snapshot(request);view=snapshot['delivery_review'];head=view['latest']
            receipt=None
            if decision!='save':
                draft=self.business.get(view['draft_id'])
                receipt=self.business.review(draft['id'],draft['draft']['draft_sha256'],decision,True,'delivery:'+digest(canonical([case_id,idempotency_key])),'版本绑定的本地交付审阅；不授予平台操作或独立合规结论。',_reuse=True)
            payload=dict(package_sha256=request['expected_package_sha256'],checks=request['checks'],decision=decision,
                         binding_source_sha256=request['expected_source_sha256'],draft_id=view['draft_id'],
                         receipt_id=receipt['id'] if receipt else None,request_sha256=request_sha)
            draft=next(iter(snapshot['content_drafts']),None)
            payload['archive'] = dict(
                schema=1, draft_sha256=draft['draft']['draft_sha256'] if draft else None,
                receipt_sha256=digest(canonical(receipt)) if receipt else None,
                automatic_checks=view['automatic_checks'], professional_gate=view['professional_gate'],
                artifacts={kind: {'id': value['id'], 'sha256': value['sha256']} if value else None
                           for kind, value in snapshot['artifacts'].items()},
            )
            return self.org._store(case_id,'delivery_review',payload,idempotency_key,_expected_head=head['id'] if head else None)

    def _archived_artifact(self, case_id, kind, artifact_id):
        with self.core.db() as db:
            row = db.execute('SELECT payload,sha,created FROM org_artifacts WHERE case_id=? AND kind=? AND id=?',
                             (case_id,kind,artifact_id)).fetchone()
        if not row:
            return None
        if digest(row[0]) != row[1]:
            raise ValueError('workspace_delivery_archive_integrity')
        payload = json.loads(row[0])
        return dict(id=artifact_id, payload=payload, sha256=row[1], created_at=row[2], intact=True)

    def _archived_content(self, case_id, payload, archive):
        if not payload['draft_id']:
            return None
        try:
            draft = self.business.get(payload['draft_id'])
            envelope = draft['draft']
            if (envelope['scope']['subject_ref'] != case_id or envelope['kind'] != 'listing'
                    or envelope['draft_sha256'] != archive['draft_sha256']
                    or recheck_draft(envelope,envelope['sources'])['status'] != 'current'):
                raise ValueError('archived_draft_changed')
            sources = []
            for ref in envelope['sources']:
                source = self.business.source(ref['id'],ref['version'])
                if source['sha256'] != ref['sha256'] or digest(canonical(source['document'])) != ref['sha256']:
                    raise ValueError('archived_source_changed')
                sources.append({key:source[key] for key in ('id','version','sha256','document','imported_at','provenance')})
            receipts = [row for row in draft['receipts'] if row['id'] == payload['receipt_id']]
            if payload['receipt_id'] and (len(receipts) != 1 or digest(canonical(receipts[0])) != archive['receipt_sha256']):
                raise ValueError('archived_receipt_changed')
            frozen = {key:draft[key] for key in ('id','draft','parent_id','created_at')}
            return dict(schema='commerce-business-private-evidence-v1',draft={**frozen,'receipts':receipts},sources=sources,
                        contains_private_business_data=True,external_execution_allowed=False)
        except (ValueError, KeyError, TypeError) as error:
            raise ValueError('workspace_delivery_archive_integrity') from error

    def _export_archive(self, case_id, expected_package_sha256, review_id, expected_review_sha256):
        self.org.case(case_id)
        review = self._archived_artifact(case_id,'delivery_review',review_id)
        if not review or not review['payload'].get('archive'):
            raise ValueError('workspace_delivery_archive_unavailable')
        if expected_review_sha256 is not None and review['sha256'] != expected_review_sha256:
            raise ValueError('workspace_delivery_archive_integrity')
        payload = review['payload']; archive = payload['archive']
        if payload['package_sha256'] != expected_package_sha256:
            raise ValueError('workspace_delivery_package_changed')
        if archive['schema'] != 1:
            raise ValueError('workspace_delivery_archive_unavailable')
        artifacts = {}
        for kind, ref in archive['artifacts'].items():
            artifact = self._archived_artifact(case_id,kind,ref['id']) if ref else None
            if ref and (not artifact or artifact['sha256'] != ref['sha256']):
                raise ValueError('workspace_delivery_archive_integrity')
            artifacts[kind] = artifact
        body = dict(schema='commerce-private-delivery-manifest-v1',version_mode='review_archive',
                    review=dict(case_id=case_id,status='archived_review',source_sha256=payload['binding_source_sha256'],
                                package_sha256=payload['package_sha256'],checks=payload['checks'],latest=review,
                                automatic_checks=archive['automatic_checks'],professional_gate=archive['professional_gate'],
                                platform_rules_verified=False,approval_scope='historical_evidence_only',external_execution_allowed=False),
                    content=self._archived_content(case_id,payload,archive),**artifacts,contains_private_business_data=True,
                    platform_submission='not_performed',external_execution_allowed=False)
        content = json.dumps(body,ensure_ascii=False,indent=2)
        return dict(filename='delivery-'+case_id+'-'+review_id+'.json',content=content,sha256=digest(content),external_execution_allowed=False)

    def export(self,case_id,expected_package_sha256,review_id=None,expected_review_sha256=None):
        with self.core.atomic():
            if review_id is not None:
                return self._export_archive(case_id,expected_package_sha256,review_id,expected_review_sha256)
            if expected_review_sha256 is not None:
                raise ValueError('workspace_delivery_archive_unavailable')
            snapshot=self.workspace.get(case_id);view=snapshot['delivery_review']
            if view['package_sha256']!=expected_package_sha256:raise ValueError('workspace_delivery_package_changed')
            body=dict(schema='commerce-private-delivery-manifest-v1',review=view,
                      content=json.loads(self.business.export(view['draft_id'])['content']) if view['draft_id'] else None,
                      images=snapshot['artifacts']['images'],contains_private_business_data=True,
                      platform_submission='not_performed',external_execution_allowed=False)
        return dict(filename='delivery-'+case_id+'.json',content=json.dumps(body,ensure_ascii=False,indent=2),external_execution_allowed=False)
