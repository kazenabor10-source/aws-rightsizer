from datetime import UTC, datetime, timedelta
from decimal import Decimal

import boto3
import pytest

from rightsizer.checks import addresses, compute, logs, volumes
from rightsizer.model import Confidence, Context
from tests.fakes import NOW, REGION, Pages, Prices, aws_context, compute_context, instance


def test_idle_instance_saves_its_whole_price():
    (finding,) = compute.check(compute_context([instance()], cpu=1.0, network=1000))
    assert (finding.kind, finding.monthly_saving) == ("idle-instance", 300)


def test_low_cpu_with_real_traffic_is_oversized_not_idle():
    (finding,) = compute.check(compute_context([instance()], cpu=1.0, network=1e9))
    assert (finding.kind, finding.monthly_saving) == ("oversized-instance", 150)
    # Memory is invisible to us, so this must never look like a safe recommendation.
    assert finding.confidence == Confidence.LOW
    assert "memory" in finding.action


def test_a_short_nightly_job_does_not_hide_an_idle_server():
    cpu = ([95.0] + [1.0] * 23) * 14
    (finding,) = compute.check(compute_context([instance()], cpu, network=1000))
    assert finding.kind == "idle-instance"


def test_two_busy_hours_a_day_are_real_work():
    cpu = ([95.0] * 2 + [1.0] * 22) * 14
    assert compute.check(compute_context([instance()], cpu, network=1000)) == []


@pytest.mark.parametrize(
    "case",
    [
        compute_context([instance()], cpu=60.0),
        compute_context([instance()], cpu=1.0, hours=24),
        compute_context([instance(tags=[("aws:autoscaling:groupName", "web")])], cpu=1.0),
        compute_context([instance(size="t3.large")], cpu=20.0),
        # The next size down has no price, so it may not exist.
        compute_context([instance(size="m7i.xlarge")], cpu=20.0),
        compute_context([], cpu=1.0),
    ],
    ids=["busy", "new", "autoscaled", "burstable", "no-smaller-size", "no-instances"],
)
def test_instances_we_leave_alone(case):
    assert compute.check(case) == []


def test_unknown_platform_is_reported_without_a_made_up_price():
    context = compute_context([instance(platform="SUSE Linux")], cpu=1.0, network=1000)
    assert compute.check(context)[0].monthly_saving is None


def volume(size, kind="gp2", attached=False):
    ec2 = boto3.client("ec2")
    zone = f"{REGION}a"
    created = ec2.create_volume(Size=size, VolumeType=kind, AvailabilityZone=zone)["VolumeId"]
    if attached:
        image = ec2.describe_images()["Images"][0]["ImageId"]
        server = ec2.run_instances(
            ImageId=image, MinCount=1, MaxCount=1, Placement={"AvailabilityZone": zone}
        )["Instances"][0]["InstanceId"]
        ec2.attach_volume(VolumeId=created, InstanceId=server, Device="/dev/sdf")
    return created


def test_unattached_volume_is_reported_only_once_it_is_old_enough():
    name = volume(100)
    today = datetime.now(UTC)
    assert volumes.check(aws_context(today)) == []
    (finding,) = volumes.check(aws_context(today + timedelta(days=15)))
    assert (finding.kind, finding.resource, finding.monthly_saving) == (
        "unattached-volume",
        name,
        10,
    )


def test_gp2_saving_includes_the_cost_of_matching_its_speed():
    name = volume(500, attached=True)
    finding = next(f for f in volumes.check(aws_context()) if f.resource == name)
    # 500 GB: $50 on gp2; $40 on gp3, plus $5 to match gp2's 250 MiB/s.
    assert finding.monthly_saving == Decimal(5)
    assert "250 MiB/s" in finding.action


@pytest.mark.parametrize(
    ("size", "expected"),
    [(100, (3000, 125)), (170, (3000, 125)), (1000, (3000, 250)), (2000, (6000, 250))],
)
def test_gp3_equivalent(size, expected):
    assert volumes.gp3_equivalent(size) == expected


def test_only_idle_addresses_are_reported():
    ec2 = boto3.client("ec2")
    idle = ec2.allocate_address(Domain="vpc")
    used = ec2.allocate_address(Domain="vpc")
    network = ec2.create_vpc(CidrBlock="10.0.0.0/16")["Vpc"]["VpcId"]
    subnet = ec2.create_subnet(VpcId=network, CidrBlock="10.0.0.0/24")["Subnet"]["SubnetId"]
    card = ec2.create_network_interface(SubnetId=subnet)["NetworkInterface"]
    ec2.associate_address(
        AllocationId=used["AllocationId"], NetworkInterfaceId=card["NetworkInterfaceId"]
    )
    assert [f.resource for f in addresses.check(aws_context())] == [idle["AllocationId"]]


def test_log_groups():
    groups = [
        {"logGroupName": "forever", "storedBytes": 5_000_000_000},
        {"logGroupName": "tiny", "storedBytes": 10},
        {"logGroupName": "managed", "storedBytes": 5_000_000_000, "retentionInDays": 30},
    ]
    client = Pages(lambda _: {"logGroups": groups})
    (finding,) = logs.check(Context(REGION, NOW, Prices(), lambda _service: client))
    assert finding.resource == "forever"
    assert finding.monthly_saving is None
