"""Administrator pause for target audits; first report writing is independent."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import threading

from fastapi import HTTPException
from app.core.security import _is_admin, _owner_from_login
from app.storage.report_audit_control import read_control, mutate_control


_dispatch_lock = threading.RLock()
_DEFAULT = {'record_type':'audit_control','paused':False,'change_version':0,'reason':'',
            'changed_at':None,'operator':None}


def pause_state():
    value = read_control()
    if value is None:
        return deepcopy(_DEFAULT)
    if (value.get('record_type')!='audit_control' or type(value.get('paused')) is not bool
            or type(value.get('change_version')) is not int or value['change_version'] < 0
            or not isinstance(value.get('reason'),str)
            or (value['change_version']>0 and (not isinstance(value.get('operator'),dict) or not value.get('changed_at')))):
        raise ValueError('核验暂停状态损坏，停止新增派发，不能按默认恢复')
    return {key:deepcopy(value.get(key)) for key in _DEFAULT}


def set_pause(login, *, paused, reason, expected_version=None):
    if not _is_admin(login):
        raise HTTPException(403,'仅管理员可以暂停或恢复核验')
    if type(paused) is not bool or not isinstance(reason,str) or not reason.strip():
        raise ValueError('暂停或恢复必须填写明确状态与原因')
    with _dispatch_lock:
        def update(record):
            version=record['change_version']
            if expected_version is not None and version != expected_version:
                raise ValueError('暂停状态已更新，请刷新后重试')
            record.update(paused=paused,change_version=version+1,reason=reason.strip(),
                changed_at=datetime.now(timezone(timedelta(hours=8))).isoformat(timespec='seconds'),
                operator=_owner_from_login(login))
        value=mutate_control(deepcopy(_DEFAULT),update)
        return {key:deepcopy(value.get(key)) for key in _DEFAULT}


def dispatch_if_allowed(prepare):
    """Same-process admission serialized with admin writes; no await here.

    The caller invokes its collector immediately after this synchronous gate
    in the same dispatch coroutine. In-flight work is never cancelled by pause.
    """
    with _dispatch_lock:
        if pause_state()['paused']:
            return False
        return prepare()
