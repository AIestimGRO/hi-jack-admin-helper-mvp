import json
from datetime import datetime, timezone

import pytest

from ops_agent.iiko import AUTH, IikoClient, IikoError, load_credentials

CREDENTIALS = {"appId": "test-app", "clientSecret": "test-secret", "apiKey": "test-key"}
PRODUCTS = "/api/nomenclature/v2/product/list"
STOCK = "/api/inventory/v1/stock_balance/list"


def test_rejects_write_before_transport():
    def forbidden(*args):
        pytest.fail("Network must not be used")
    client = IikoClient(CREDENTIALS, transport=forbidden)
    with pytest.raises(ValueError):
        client.read("/api/inventory/v1/incoming_invoice/create", {})
    with pytest.raises(ValueError):
        client.read(AUTH, {})


def test_pagination_and_token_reuse():
    calls = []
    def transport(path, payload, token):
        calls.append((path, payload, token))
        if path == AUTH:
            return {"token": "fake"}
        assert token == "fake"
        offset = payload["offset"]
        return {"items": [{"productId": str(offset)}], "offset": offset, "totalCount": 2}
    client = IikoClient(CREDENTIALS, transport=transport, min_interval=0)
    assert client.products() == [{"productId": "0"}, {"productId": "1"}]
    assert [c[0] for c in calls] == [AUTH, PRODUCTS, PRODUCTS]
    assert calls[-1][1]["offset"] == 1


@pytest.mark.parametrize("second", [
    {"items": [], "totalCount": 2},
    {"items": [{}], "totalCount": 3},
    {"items": [{}], "offset": 0, "totalCount": 2},
])
def test_partial_pagination_fails(second):
    def transport(path, payload, token):
        if path == AUTH:
            return {"token": "fake"}
        if payload["offset"] == 0:
            return {"items": [{}], "totalCount": 2}
        return second
    client = IikoClient(CREDENTIALS, transport=transport, min_interval=0)
    with pytest.raises(IikoError):
        client.products()


def test_refresh_only_once_on_401():
    calls = []
    def transport(path, payload, token):
        calls.append(path)
        if path == AUTH:
            return {"token": "fake"}
        raise IikoError(path, 401)
    client = IikoClient(CREDENTIALS, transport=transport, min_interval=0)
    with pytest.raises(IikoError):
        client.read(PRODUCTS, {})
    assert calls == [AUTH, PRODUCTS, AUTH, PRODUCTS]


def test_rate_limit_is_not_retried():
    calls = []
    def transport(path, payload, token):
        calls.append(path)
        if path == AUTH:
            return {"token": "fake"}
        raise IikoError(path, 429)
    client = IikoClient(CREDENTIALS, transport=transport, min_interval=0)
    with pytest.raises(IikoError) as error:
        client.products()
    assert error.value.status == 429
    assert calls == [AUTH, PRODUCTS]


def test_stock_moscow_time():
    def transport(path, payload, token):
        if path == AUTH:
            return {"token": "fake"}
        assert path == STOCK
        assert payload["balanceAt"] == "2026-12-02T03:00:00"
        assert payload["organizationId"] == "test-org"
        return {"items": [], "totalCount": 0}
    client = IikoClient(CREDENTIALS, transport=transport, min_interval=0)
    assert client.stock("test-org", datetime(2026, 12, 2, tzinfo=timezone.utc)) == []
    with pytest.raises(ValueError):
        client.stock("test-org", datetime(2026, 12, 2))


def test_credentials_private_file(tmp_path):
    path = tmp_path / "iiko.json"
    path.write_text(json.dumps(CREDENTIALS))
    path.chmod(0o600)
    assert load_credentials(path) == CREDENTIALS
    path.chmod(0o644)
    with pytest.raises(ValueError):
        load_credentials(path)


def test_credentials_symlink_rejected(tmp_path):
    path = tmp_path / "iiko.json"
    path.write_text(json.dumps(CREDENTIALS))
    path.chmod(0o600)
    link = tmp_path / "link"
    link.symlink_to(path)
    with pytest.raises(OSError):
        load_credentials(link)


def _acl(uid, group_perm=0, other_perm=0, extra=()):
    import struct
    undef = 0xffffffff
    entries = [(1,4,undef),(2,4,uid),(4,group_perm,undef),
               (16,4,undef),(32,other_perm,undef),*extra]
    return struct.pack("<I",2)+b"".join(struct.pack("<HHI",*entry) for entry in entries)


def test_systemd_named_service_reader_acl():
    from ops_agent.iiko import _private_service_acl
    assert _private_service_acl(_acl(999),999)
    assert not _private_service_acl(_acl(999),998)
    assert not _private_service_acl(_acl(999,group_perm=4),999)
    assert not _private_service_acl(_acl(999,other_perm=4),999)
    assert not _private_service_acl(_acl(999,extra=[(2,4,1000)]),999)
    assert not _private_service_acl(_acl(999)[:-1],999)
    assert not _private_service_acl(_acl(0),0)


def test_plain_group_read_still_rejected(tmp_path, monkeypatch):
    path = tmp_path / "iiko.json"
    path.write_text(json.dumps(CREDENTIALS))
    path.chmod(0o440)
    monkeypatch.setenv("CREDENTIALS_DIRECTORY",str(tmp_path))
    with pytest.raises(ValueError):
        load_credentials(path)


def test_systemd_credential_gate_requires_exact_context_and_acl(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import stat
    import ops_agent.iiko as module

    d = tmp_path / "hi-jack-ops-iiko-test.service"
    d.mkdir(mode=0o700)
    path = d / "iiko.json"
    path.write_text(json.dumps(CREDENTIALS))
    path.chmod(0o440)
    real_stat = type(d).stat
    def directory_stat(p,*args,**kwargs):
        if p == d:
            return SimpleNamespace(st_mode=stat.S_IFDIR | 0o510,st_uid=0)
        return real_stat(p,*args,**kwargs)
    monkeypatch.setattr(type(d),"stat",directory_stat)
    monkeypatch.setattr(module,"_SYSTEMD_CREDENTIAL_DIRS",frozenset({d}))
    monkeypatch.setattr(module.os,"geteuid",lambda:999)
    monkeypatch.setattr(module.os,"getxattr",lambda fd,name:_acl(999))
    info=SimpleNamespace(st_mode=stat.S_IFREG | 0o440,st_uid=0)
    monkeypatch.setenv("CREDENTIALS_DIRECTORY",str(d))
    assert module._systemd_credential_allowed(path,42,info)
    monkeypatch.delenv("CREDENTIALS_DIRECTORY")
    assert not module._systemd_credential_allowed(path,42,info)
    monkeypatch.setenv("CREDENTIALS_DIRECTORY",str(d))
    assert not module._systemd_credential_allowed(d/"other.json",42,info)
    assert not module._systemd_credential_allowed(path,42,SimpleNamespace(st_mode=stat.S_IFREG|0o444,st_uid=0))
    monkeypatch.setattr(module.os,"getxattr",lambda fd,name:_acl(999,group_perm=4))
    assert not module._systemd_credential_allowed(path,42,info)


def test_systemd_acl_load_and_group_denial(tmp_path,monkeypatch):
    import os
    import stat
    import struct
    import ops_agent.iiko as module
    # Real POSIX ACL on the CI filesystem; simulate only systemd's directory
    # ownership and service UID if the test runner is not root.
    d=tmp_path/"hi-jack-ops-iiko-test.service"
    d.mkdir(mode=0o700)
    path=d/"iiko.json"
    path.write_text(json.dumps(CREDENTIALS))
    uid=999 if os.geteuid()!=999 else 998
    try:
        os.setxattr(path,"system.posix_acl_access",_acl(uid))
    except OSError:
        pytest.skip("CI filesystem does not support POSIX ACL")
    assert stat.S_IMODE(path.stat().st_mode)==0o440
    from types import SimpleNamespace
    real_fstat=os.fstat
    real_stat=type(d).stat
    def file_stat(fd):
        st=real_fstat(fd)
        return SimpleNamespace(st_uid=0,st_mode=st.st_mode)
    def directory_stat(p,*args,**kwargs):
        st=real_stat(p,*args,**kwargs)
        return SimpleNamespace(st_uid=0,st_mode=st.st_mode) if p==d else st
    monkeypatch.setattr(module,"_SYSTEMD_CREDENTIAL_DIRS",frozenset({d}))
    monkeypatch.setenv("CREDENTIALS_DIRECTORY",str(d))
    monkeypatch.setattr(type(d),"stat",directory_stat)
    monkeypatch.setattr(module.os,"geteuid",lambda:uid)
    with monkeypatch.context() as m:
        m.setattr(module.os,"fstat",file_stat)
        assert load_credentials(path)==CREDENTIALS
        os.setxattr(path,"system.posix_acl_access",_acl(uid,group_perm=4))
        with pytest.raises(ValueError):
            load_credentials(path)
