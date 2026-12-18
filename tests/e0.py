"""E0 本机上传对照。耗时和 Python 峰值内存分轮采集。"""

import threading
import tracemalloc
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from time import perf_counter_ns

from tests.m1 import (
    MANIFEST,
    Upload,
    authenticated,
    begin,
    content,
    directory,
    get_batch,
    send_file,
    snapshot,
)


def elapsed_ms(start):
    return round((perf_counter_ns() - start) / 1_000_000, 3)


def measure_batch(server, workers, *, memory=False):
    server.set_time(MANIFEST["now"])
    valid = [
        Upload(f"日志/{i:02d}.md", (f"# 虚构项目 {i}\n" + "完成接口复核。\n" * 100).encode())
        for i in range(19)
    ]
    files = valid[:9] + [Upload("损坏.txt", b"bad\xff\x00text")] + valid[9:]
    with authenticated(server) as client:
        # 两组都预先上传同一路径，预热认证、存储和数据库连接。
        seed = begin(client, valid[:1])
        existing = send_file(client, seed, 1, valid[0])
        assert existing["status"] == "received"

        active = peak = 0
        lock = threading.Lock()

        def upload(pair):
            nonlocal active, peak
            position, file = pair
            started = perf_counter_ns()
            with lock:
                active += 1
                peak = max(peak, active)
            try:
                item = send_file(client, batch_id, position, file)
            finally:
                with lock:
                    active -= 1
            row = {
                "position": position,
                "size_bytes": len(file.content),
                "status": item["status"],
                "error_code": item["error_code"],
            }
            if not memory:
                row["elapsed_ms"] = elapsed_ms(started)
            return row, item

        record = {
            "workers": workers,
            "file_count": len(files),
            "size_bytes": sum(len(f.content) for f in files),
        }
        if memory:
            tracemalloc.start()
        try:
            start = perf_counter_ns()
            batch_id = begin(client, files)
            with ThreadPoolExecutor(max_workers=workers) as pool:
                responses = list(pool.map(upload, enumerate(files, 1)))
            final = get_batch(client, batch_id)
            if memory:
                record["python_peak_bytes"] = tracemalloc.get_traced_memory()[1]
            else:
                record["batch_ms"] = elapsed_ms(start)
        finally:
            if memory:
                tracemalloc.stop()

        # 核对状态、失败位置、数据库和实际原件，验证时间均不计入批次时延。
        assert peak <= workers and (peak > 1 if workers > 1 else peak == 1), "未形成分组对照"
        rows = [row for row, _ in responses]
        counts = Counter(row["status"] for row in rows)
        assert counts == {"received": 18, "reused": 1, "failed": 1}, counts
        assert final["items"] == [item for _, item in responses]
        assert final["items"][0]["version_id"] == existing["version_id"]
        assert rows[9]["status"] == "failed" and rows[9]["error_code"] == "invalid_encoding"
        db = snapshot(server)
        listing = directory(client)
        assert len(listing) == len(db["documents"]) == len(db["versions"]) == len(valid)
        originals = {
            item["relative_path"]: content(client, item).raise_for_status().content
            for item in listing
        }
        assert originals == {file.name: file.content for file in valid}
        version_map = {item["relative_path"]: item["version_id"] for item in listing}
        for item in final["items"]:
            assert version_map.get(item["relative_path"]) == item["version_id"]
        record.update(
            items=rows,
            counts=dict(counts),
            documents=len(listing),
            peak_client_puts=peak,
            extra_versions=len(db["versions"]) - len(valid),
        )
        return record


def fault_checks(server):
    """真实 HTTP 中断、相同位置重复提交和同一旧版本的并发替换。"""
    server.set_time(MANIFEST["now"])
    file = Upload("故障恢复.txt", b"initial\n" * 2048)
    with authenticated(server) as client:
        batch_id = begin(client, [file])
        path = f"uploads/{batch_id}/items/1"
        request = client.build_request("PUT", path, files={"file": (file.name, file.content)})
        body = request.read()

        class Interrupted(Exception):
            pass

        def incomplete():
            yield body[: len(body) // 2]
            raise Interrupted

        # 在 multipart 请求的一半主动断开。保持实际 Content-Length，不能误收为短文件。
        try:
            client.put(
                path,
                content=incomplete(),
                headers={
                    "Content-Type": request.headers["Content-Type"],
                    "Content-Length": str(len(body)),
                },
            )
        except Interrupted:
            pass
        else:
            raise AssertionError("未触发预定断流")
        interrupted = get_batch(client, batch_id)["items"][0]
        assert interrupted["status"] in {"pending", "failed"} and not interrupted["version_id"]
        assert not snapshot(server)["versions"] and not directory(client)

        recovered = send_file(client, batch_id, 1, file)
        replay = send_file(client, batch_id, 1, file)
        assert recovered["status"] == "received"
        assert replay == recovered
        assert len(snapshot(server)["versions"]) == 1
        assert content(client, recovered).raise_for_status().content == file.content

        # 两批替换在同一预期版本上准备好后一起发送，胜者与线程次序无关。
        previous = recovered["version_id"]
        candidates = [Upload(file.name, f"revision-{i}".encode(), previous) for i in range(2)]
        batches = [begin(client, [candidate]) for candidate in candidates]
        barrier = threading.Barrier(2, timeout=10)

        def replace(index):
            barrier.wait()
            return send_file(client, batches[index], 1, candidates[index])

        with ThreadPoolExecutor(max_workers=2) as pool:
            changes = list(pool.map(replace, range(2)))
        statuses = [item["status"] for item in changes]
        assert sorted(statuses) == ["failed", "received"], statuses
        winner = statuses.index("received")
        conflict = changes[1 - winner]["error_code"]
        assert conflict == "version_conflict"
        [latest] = directory(client)
        assert latest["document_id"] == recovered["document_id"]
        assert latest["version_id"] == changes[winner]["version_id"] != previous
        assert content(client, latest).raise_for_status().content == candidates[winner].content
        db = snapshot(server)
        assert len(db["documents"]) == 1 and len(db["versions"]) == 2
        assert {row["version_id"] for row in db["versions"]} == {previous, latest["version_id"]}
        return {
            "interrupted_status": interrupted["status"],
            "retry_status": recovered["status"],
            "replay_status": replay["status"],
            "replay_same_version": replay["version_id"] == previous,
            "replacement_statuses": statuses,
            "conflict": conflict,
            "final_documents": len(db["documents"]),
            "final_versions": len(db["versions"]),
        }
