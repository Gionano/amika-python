"""Large managed receipt admission has its own deadline and cancellation fence."""

import asyncio

import pytest

from amika.pap.config import PapConfig
from amika.pap.contracts import PapError
from amika.pap.provider_resolver import ProviderResolver


class Provider:
    def __init__(self, delay):
        self.delay = delay
        self.closed = False

    async def prepare(self, cancel_event=None):
        await asyncio.sleep(self.delay)
        return self

    async def generate(self, *args):
        pytest.fail('Preparation must never generate.')

    async def cancel(self):
        pass

    async def release(self):
        self.closed = True


def test_external_health_deadline_does_not_truncate_managed_verification():
    async def scenario():
        provider = Provider(.06)
        config = PapConfig(provider='sdcpp', health_timeout_ms=1, managed_prepare_timeout_ms=500)
        resolver = ProviderResolver(config, factories={'sdcpp': lambda cfg: provider})
        assert await resolver.prepare() is provider
        await resolver.release()
        assert provider.closed
    asyncio.run(scenario())


def test_managed_timeout_and_reconfigure_use_new_budget_without_paid_fallback():
    async def scenario():
        seen = []
        def factory(cfg):
            seen.append('sdcpp')
            return Provider(.06)
        resolver = ProviderResolver(PapConfig(provider='sdcpp', managed_prepare_timeout_ms=500),
                                    factories={'sdcpp': factory,
                                               'cloud': lambda cfg: pytest.fail('Paid fallback')})
        await resolver.reconfigure(PapConfig(provider='sdcpp', managed_prepare_timeout_ms=1))
        with pytest.raises(PapError) as error:
            await resolver.prepare()
        assert error.value.code == 'TIMEOUT' and seen == ['sdcpp']
        await resolver.release()
    asyncio.run(scenario())


@pytest.mark.parametrize('value', [0, -1, True, 900001, 1.5])
def test_managed_budget_is_bounded(value):
    with pytest.raises(PapError):
        PapConfig.from_mapping({'managedPrepareTimeoutMs': value})
