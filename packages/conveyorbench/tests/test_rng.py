import pytest
from conveyorbench.rng import MAX_SAFE_INT, KeyedRng, derive_controller_seed

KEY = b"k" * 32


def test_same_key_and_stream_reproduce_the_sequence():
    a, b = KeyedRng(KEY, "s"), KeyedRng(KEY, "s")
    assert [a.u64() for _ in range(9)] == [b.u64() for _ in range(9)]


def test_different_streams_and_keys_differ():
    base = [KeyedRng(KEY, "s").u64() for _ in range(1)]
    assert base != [KeyedRng(KEY, "t").u64()]
    assert base != [KeyedRng(b"j" * 32, "s").u64()]


def test_fork_does_not_perturb_parent():
    a, b = KeyedRng(KEY, "s"), KeyedRng(KEY, "s")
    a.fork("child").u64()
    assert a.u64() == b.u64()


def test_known_vector_is_pinned():
    # Pinned so any change to the construction (and therefore to every generated scenario) is caught.
    import hashlib
    import hmac

    block = hmac.new(KEY, b"s\x00" + (0).to_bytes(8, "big"), hashlib.sha256).digest()
    assert KeyedRng(KEY, "s").u64() == int.from_bytes(block[:8], "big")


def test_randbelow_bounds_and_coverage():
    r = KeyedRng(KEY, "bounds")
    seen = {r.randbelow(7) for _ in range(500)}
    assert seen == set(range(7))
    with pytest.raises(ValueError):
        r.randbelow(0)


def test_randint_is_inclusive():
    r = KeyedRng(KEY, "ri")
    values = {r.randint(3, 5) for _ in range(300)}
    assert values == {3, 4, 5}


def test_weighted_index_respects_zero_weights():
    r = KeyedRng(KEY, "w")
    assert {r.weighted_index([0, 5, 0]) for _ in range(50)} == {1}


def test_shuffle_is_a_permutation():
    r = KeyedRng(KEY, "sh")
    items = list(range(20))
    r.shuffle(items)
    assert sorted(items) == list(range(20)) and items != list(range(20))


def test_short_key_is_rejected():
    with pytest.raises(ValueError):
        KeyedRng(b"short", "s")


def test_controller_seed_is_53_bit_and_stable():
    sha = "ab" * 32
    s1 = derive_controller_seed(b"secret-secret-16", sha)
    assert 0 <= s1 <= MAX_SAFE_INT
    assert s1 == derive_controller_seed(b"secret-secret-16", sha)
    assert s1 != derive_controller_seed(b"another-secret-1", sha)


def test_randbelow_rejects_ranges_above_2_pow_64():
    r = KeyedRng(KEY, "big")
    assert 0 <= r.randbelow(2**64) < 2**64
    with pytest.raises(ValueError):
        r.randbelow(2**64 + 1)
    with pytest.raises(ValueError):
        r.randint(0, 2**64)


def test_fork_labels_cannot_alias():
    r = KeyedRng(KEY, "root")
    with pytest.raises(ValueError):
        r.fork("a/b")
    with pytest.raises(ValueError):
        r.fork("")
    with pytest.raises(ValueError):
        KeyedRng(KEY, "bad\x00stream")
