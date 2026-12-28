"""The cache that is limited by weight (issue #564)."""

from erp_core.weighted_cache import WeightedCache


def test_what_was_used_longest_ago_makes_room() -> None:
    cache: WeightedCache[str, int] = WeightedCache(10)
    cache.put("a", 1, 4)
    cache.put("b", 2, 4)
    assert cache.get("a") == 1
    cache.put("c", 3, 4)
    assert cache.keys() == ["a", "c"]
    assert cache.weight == 8


def test_an_entry_that_is_put_again_weighs_once() -> None:
    cache: WeightedCache[str, int] = WeightedCache(10)
    cache.put("a", 1, 9)
    cache.put("a", 2, 3)
    assert (cache.get("a"), cache.weight, len(cache)) == (2, 3, 1)


def test_one_that_is_too_heavy_is_alone_and_only_until_the_next() -> None:
    cache: WeightedCache[str, int] = WeightedCache(10)
    cache.put("a", 1, 1)
    cache.put("huge", 2, 100)
    assert cache.keys() == ["huge"]
    cache.put("b", 3, 1)
    assert cache.keys() == ["b"]


def test_dropping_frees_the_weight() -> None:
    cache: WeightedCache[tuple[str, int], int] = WeightedCache(10)
    for number in range(3):
        cache.put(("a", number), number, 2)
    cache.put(("b", 0), 9, 2)
    assert cache.drop_where(lambda key: key[0] == "a") == 3
    assert (cache.keys(), cache.weight) == ([("b", 0)], 2)
    assert cache.clear() == 1
    assert cache.weight == 0
