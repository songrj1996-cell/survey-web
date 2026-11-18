"""Durable revision records, isolated from original audit jobs and ledgers."""
from copy import deepcopy
import hashlib
import json

from app.core import config
from app.storage.report_audit_jobs import JobStore


class AuditRevisionStore(JobStore):
    def __init__(self, root=None):
        super().__init__(root if root is not None else config.REPORT_AUDIT_REVISIONS_DIR)

    @staticmethod
    def _digest(record):
        mutable={'id','revision','state','job_id','actual_changes','immutable_snapshot_sha256'}
        frozen={key:value for key,value in record.items() if key not in mutable}
        return hashlib.sha256(json.dumps(frozen,ensure_ascii=False,sort_keys=True,default=str).encode()).hexdigest()

    def _validate(self,record,identifier):
        if (record.get('id')!=identifier or record.get('record_type')!='audit_revision'
                or record.get('immutable_snapshot_sha256')!=self._digest(record)):
            raise ValueError('核验修订原始快照与固定摘要不一致')

    def create(self,identifier,value):
        initial=deepcopy(value);initial['immutable_snapshot_sha256']=self._digest(initial)
        result,created=super().create(identifier,initial)
        self._validate(result,identifier)
        return result,created

    def read(self,identifier):
        result=super().read(identifier)
        if result is not None:self._validate(result,identifier)
        return result

    def mutate(self,identifier,callback,*,expected_revision=None):
        def guarded(record):
            self._validate(record,identifier)
            previous=deepcopy(record.get('actual_changes',[]));job_id=record.get('job_id')
            result=callback(record)
            self._validate(record,identifier)
            if record.get('actual_changes',[])[:len(previous)]!=previous:
                raise ValueError('已保存修订差异不得删除或替换')
            if job_id is not None and record.get('job_id')!=job_id:
                raise ValueError('修订已绑定的任务不得替换')
            return result
        return super().mutate(identifier,guarded,expected_revision=expected_revision)
