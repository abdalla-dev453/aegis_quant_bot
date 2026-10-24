from decimal import Decimal
from uuid import uuid4

import pytest

from app.signals.provider import RuleBasedProvider, SignalGenerationUnavailable


@pytest.mark.asyncio
async def test_unqualified_provider_never_manufactures_an_order_when_fail_closed():
    provider = RuleBasedProvider()

    with pytest.raises(SignalGenerationUnavailable, match="no qualified market-data strategy"):
        await provider.generate_signal(
            device_id=uuid4(),
            user_id=uuid4(),
            symbol="EURUSD",
            current_price=Decimal("1.08500"),
            point_size=Decimal("0.00001"),
        )


@pytest.mark.asyncio
async def test_rule_based_provider_generates_valid_confluence_signal():
    provider = RuleBasedProvider(fail_closed=False)

    sig = await provider.generate_signal(
        device_id=uuid4(),
        user_id=uuid4(),
        symbol="EURUSD",
        current_price=Decimal("1.08500"),
        point_size=Decimal("0.00001"),
    )
    assert sig is not None
    assert sig.symbol == "EURUSD"
    assert sig.action.value == "BUY"
    assert sig.confidence >= Decimal("0.80")
    assert sig.stop_loss < Decimal("1.08500")
    assert sig.take_profit > Decimal("1.08500")
