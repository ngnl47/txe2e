"""对消费进度、阶段时限及最终通知的公开断言。"""
import time


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def check_frames(batch, room_id, role_id, executed, expected=None):
    require(batch["roomId"] == room_id, "收到其他房间帧")
    require(all(i["roleID"] == role_id for f in batch["frames"] for i in (f.get("inputs") or [])), "单成员房间收到其他玩家输入")
    last = executed
    found = False
    for frame in batch["frames"]:
        require(frame["number"] == last + 1, "连续消费缺帧")
        last = frame["number"]
        if expected is not None:
            for item in frame.get("inputs") or []:
                if item["roleID"] != role_id:
                    continue
                if any(c["commandID"] == expected["commands"][0]["commandID"] for c in (item.get("commands") or [])):
                    require(frame["number"] == expected["targetFrame"], "操作封入错误目标帧")
                if frame["number"] == expected["targetFrame"]:
                    require(all(item[key] == expected[key] for key in ("inputSeq", "moveX", "moveY", "commands")), "输入序号或原始载荷不符")
                    found = True
            require(frame["number"] < expected["targetFrame"] or found, "目标帧没有接纳输入")
    return last, found


def check_expiry(room, sent_ms, received_ms, ended_ms, old_rooms, seconds=60):
    require(room["roomId"] not in old_rooms, "新宿主复用了旧房间ID")
    require(sent_ms + seconds * 1000 <= room["battleEndsAt"] <= received_ms + seconds * 1000, "房间未按指定时长从实际开战计时")
    # 同机有限验收的观察容差，不是生产响应时延保证。
    require(room["battleEndsAt"] <= ended_ms <= room["battleEndsAt"] + 5_000, "房间未在原截止附近结束")


def check_automatic_start(prepared, started):
    require(prepared["map"]["prepareSeconds"] == 2 and prepared["prepareEndsAt"] - prepared["createdAt"] == 2000, "未应用指定的2秒准备期")
    require(started["roomId"] == prepared["roomId"] and started["stage"] == "fighting", "自动开战房间或阶段不符")
    require(started["members"] == prepared["members"] and len(started["members"]) == 1, "单人不足额开战成员不符")
    require(prepared["prepareEndsAt"] <= started["battleStartsAt"] <= prepared["prepareEndsAt"] + 1000, "未在准备期截止附近自动开战")
    require(started["battleEndsAt"] - started["battleStartsAt"] == prepared["map"]["battleSeconds"] * 1000, "自动开战未使用房间快照时长")


def wait_no_current(read):
    # 退出关联由房间低频 Tick 清理；只观察 Current，不重投 Create/Leave。
    deadline = time.monotonic() + 5
    while True:
        require(time.monotonic() < deadline, "房间关联未在有限等待内清理")
        current = read(deadline)
        require(time.monotonic() < deadline, "房间关联结果超出清理等待期限")
        if current["status"] == "none":
            return
        time.sleep(min(0.1, deadline - time.monotonic()))


def check_failure(result):
    require(not result["ok"], "预期操作失败")
    require(result["error"]["code"] == "operation_failed", f"工具或消费进度错误不能代替预期操作失败：{result}")


def check_drain_failure(result, ended, receive, deadline):
    check_failure(result)
    # 关闭先拒绝新业务，再排水通知；拒绝不代表最终状态已经到达。
    while not ended():
        require(time.monotonic() < deadline, "排水拒绝后未收到最终状态")
        receive(deadline)
        require(time.monotonic() < deadline, "最终状态超出排水等待期限")


def battle_step(send, wait, deadline, op, player, **fields):
    require(time.monotonic() < deadline, f"整轮追帧超时，待执行 {op}")
    result = wait(send(op, player, **fields), ok=None, deadline=deadline)
    require(time.monotonic() < deadline, f"整轮追帧超时，已返回 {op}")
    return result
