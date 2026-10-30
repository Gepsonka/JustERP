from erp_core.hooks import get_hooks, hook


async def test_hook_registry_orders_by_priority() -> None:
    @hook("test.Doc", "before_save", priority=20)
    async def second() -> None:
        pass

    @hook("test.Doc", "before_save", priority=5)
    async def first() -> None:
        pass

    fns = get_hooks("test.Doc", "before_save")
    assert fns[0] is first
    assert fns[1] is second
