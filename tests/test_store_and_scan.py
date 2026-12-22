import json
from datetime import timedelta
from decimal import Decimal

import boto3
import pytest

from rightsizer import scanner
from rightsizer.model import Confidence, Finding, Status
from tests.fakes import NOW, REGION, Prices

LATER = NOW + timedelta(days=1)


def finding(resource="vol-1", check="ebs", saving="10", region=REGION):
    amount = None if saving is None else Decimal(saving)
    return Finding(check, "kind", region, resource, "Do it.", Confidence.HIGH, amount)


def status_of(store, f):
    return store.get(f.id)["status"]


def test_a_repeat_is_not_new_and_keeps_its_first_date(store):
    f = finding()
    assert store.reconcile("ebs", REGION, [f], NOW) == [f]
    assert store.reconcile("ebs", REGION, [f], LATER) == []
    item = store.get(f.id)
    assert (item["first_seen"], item["last_seen"]) == (NOW.isoformat(), LATER.isoformat())


def test_a_fixed_finding_is_resolved_and_later_expires(store):
    f = finding()
    store.reconcile("ebs", REGION, [f], NOW)
    store.reconcile("ebs", REGION, [], LATER)
    item = store.get(f.id)
    assert item["status"] == Status.RESOLVED
    assert item["expires_at"] == int((LATER + timedelta(days=90)).timestamp())


def test_a_problem_that_returns_is_new_again_and_does_not_expire(store):
    f = finding()
    store.reconcile("ebs", REGION, [f], NOW)
    store.reconcile("ebs", REGION, [], NOW)
    assert store.reconcile("ebs", REGION, [f], LATER) == [f]
    assert status_of(store, f) == Status.OPEN
    assert "expires_at" not in store.get(f.id)


def test_dismissed_findings_stay_dismissed(store):
    f = finding()
    store.reconcile("ebs", REGION, [f], NOW)
    store.set_status(f.id, Status.DISMISSED)
    assert store.reconcile("ebs", REGION, [f], LATER) == []
    assert status_of(store, f) == Status.DISMISSED


def test_results_only_affect_their_own_check_and_region(store):
    other_check, other_region = finding(check="eip"), finding(region="us-east-1")
    store.reconcile("eip", REGION, [other_check], NOW)
    store.reconcile("ebs", "us-east-1", [other_region], NOW)
    store.reconcile("ebs", REGION, [], LATER)
    assert status_of(store, other_check) == Status.OPEN
    assert status_of(store, other_region) == Status.OPEN


def test_a_resolved_finding_cannot_be_reopened_by_hand(store):
    f = finding()
    store.reconcile("ebs", REGION, [f], NOW)
    store.reconcile("ebs", REGION, [], NOW)
    assert store.set_status(f.id, Status.OPEN) is None
    assert store.set_status("missing", Status.OPEN) is None


@pytest.fixture
def checks(monkeypatch):
    registry = {}
    monkeypatch.setattr(scanner, "CHECKS", registry)
    return registry


def run(store, now=NOW):
    return scanner.scan([REGION], store, Prices(), lambda *a, **k: None, now)


def test_a_failed_check_does_not_resolve_its_findings_or_stop_others(store, checks):
    f, address = finding(), finding("eip-1", "eip")
    checks["ebs"] = lambda _: [f]
    run(store)

    def broken(_):
        raise RuntimeError("AccessDenied")

    checks.update(ebs=broken, eip=lambda _: [address])
    new, failed = run(store, LATER)
    assert failed == [f"ebs/{REGION}"]
    assert new == [address]
    assert status_of(store, f) == Status.OPEN


def test_digest_puts_the_largest_saving_first_and_admits_unknowns():
    text = scanner.digest([finding("small", saving="5"), finding("big"), finding("x", saving=None)])
    assert "3 new findings, worth up to $15.00" in text
    assert text.index("big") < text.index("small")
    assert "1 more" in text


def test_handler_end_to_end(table, monkeypatch, capsys):
    boto3.client("ec2").allocate_address(Domain="vpc")
    topic = boto3.client("sns").create_topic(Name="digest")["TopicArn"]
    monkeypatch.setenv("TABLE_NAME", "findings")
    monkeypatch.setenv("TOPIC_ARN", topic)
    monkeypatch.setenv("REGIONS", REGION)
    monkeypatch.setattr(scanner, "AwsPriceBook", lambda _client: Prices())
    result = scanner.handler({}, None)
    assert result == {"new": 1, "failed": []}
    metric = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert metric["FailedChecks"] == 0
