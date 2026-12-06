"""Native ack offsets must never collapse a burst's distinct synthetic inputs."""
from concurrent.futures import ThreadPoolExecutor
from native_ids import NativeIds


def test_burst_ids_unique_with_frozen_start_and_concurrent_senders():
    ids = NativeIds(start=1000)
    with ThreadPoolExecutor(max_workers=5) as pool:
        values = list(pool.map(lambda _: ids.next(), range(20)))
    assert sorted(values) == list(range(1000, 1020))
