from decimal import Decimal

from rightsizer.pricing import AwsPriceBook
from tests.fakes import Pages, price_product


def book(*products):
    calls = []

    def respond(arguments):
        calls.append(arguments)
        return {"PriceList": list(products)}

    return AwsPriceBook(Pages(respond)), calls


def test_instance_price_is_monthly_and_cached():
    prices, calls = book(price_product("CAN1-BoxUsage:m7i.large", "Hrs", "0.10"))
    for _ in range(3):
        assert prices.instance("ca-central-1", "m7i.large", "Linux/UNIX") == Decimal("73.00")
    assert len(calls) == 1


def test_an_ambiguous_price_is_unknown():
    prices, _ = book(
        price_product("BoxUsage:m7i.large", "Hrs", "0.10"),
        price_product("BoxUsage:m7i.large", "Hrs", "0.12"),
    )
    assert prices.instance("us-east-1", "m7i.large", "Linux/UNIX") is None


def test_a_price_in_the_wrong_unit_is_unknown():
    prices, _ = book(price_product("BoxUsage:m7i.large", "Quantity", "0.10"))
    assert prices.instance("us-east-1", "m7i.large", "Linux/UNIX") is None


def test_an_unknown_platform_is_never_looked_up():
    prices, calls = book()
    assert prices.instance("us-east-1", "m7i.large", "Red Hat Enterprise Linux") is None
    assert calls == []


def test_gp3_bills_only_what_exceeds_the_free_allowance():
    prices, _ = book(
        price_product("EBS:VolumeUsage.gp3", "GB-Mo", "0.08"),
        price_product("EBS:VolumeP-IOPS.gp3", "IOPS-Mo", "0.005"),
        price_product("EBS:VolumeP-Throughput.gp3", "GiBps-mo", "40.96"),
    )
    assert prices.volume("us-east-1", "gp3", 100, 3000, 125) == Decimal("8.00")
    # 100 GB, 1000 extra IOPS and 125 extra MiB/s.
    assert prices.volume("us-east-1", "gp3", 100, 4000, 250) == Decimal("18.00")


def test_a_missing_part_makes_the_whole_price_unknown():
    prices, _ = book(price_product("EBS:VolumeUsage.gp3", "GB-Mo", "0.08"))
    assert prices.volume("us-east-1", "gp3", 100, 4000, 125) is None


def test_idle_address():
    prices, _ = book(
        price_product("PublicIPv4:IdleAddress", "Hrs", "0.005"),
        price_product("PublicIPv4:InUseAddress", "Hrs", "0.007"),
    )
    assert prices.idle_address("us-east-1") == Decimal("3.650")


def test_multi_az_volumes_do_not_make_the_normal_price_ambiguous():
    # Since November 2026 the same query also returns multi-AZ products, at twice the price.
    prices, _ = book(
        price_product("EBS:VolumeUsage.gp3", "GB-Mo", "0.08"),
        price_product("EBS:VolumeUsage.MULTI_AZ_1.gp3", "GB-Mo", "0.16"),
        price_product("EBS:VolumeP-Throughput.gp3", "GiBps-mo", "40.96"),
        price_product("EBS:VolumeP-Throughput.MULTI_AZ_1.gp3", "GiBps-mo", "81.92"),
    )
    assert prices.volume("us-east-1", "gp3", 100, 3000, 250) == Decimal("13.00")


def test_hourly_prices_work_with_either_spelling_of_the_unit():
    prices, _ = book(price_product("PublicIPv4:IdleAddress", "Hours", "0.005"))
    assert prices.idle_address("us-east-1") == Decimal("3.650")
