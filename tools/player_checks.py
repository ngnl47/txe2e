"""对消费进度、阶段时限及最终通知的公开断言。"""
import time

from tools.player import until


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
    # 只观察 Current，不重投 Create/Leave。
    return until(read, lambda current: current["status"] == "none", deadline=time.monotonic() + 5, interval=.1)


def check_failure(result):
    require(not result["ok"], "预期操作失败")
    require(result["error"]["code"] == "operation_failed", f"工具或消费进度错误不能代替预期操作失败：{result}")


def check_retired_resume(result, room_id, before, after):
    """仅在宿主已退出且端点未被接管时，核对旧连接无法恢复。"""
    require(result["ok"] is False, "已退出宿主的旧连接恢复成功")
    require(result["error"]["code"] in ("operation_failed", "deadline_exceeded"), f"旧端点恢复返回非预期错误：{result}")
    require(after["generation"] == before["generation"] + 1, "未观察到一次新的连接尝试")
    require(before["roomId"] == after["roomId"] == room_id, "恢复尝试改变了原房间")
    require(before["timelineId"] == after["timelineId"], "恢复尝试改变了原时间线")
    require(before["executedFrame"] == after["executedFrame"], "恢复失败后执行帧发生变化")
    require(after["inputReady"] is False, "恢复失败后仍允许战斗输入")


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


def consume_battle_batch(bot, player, deadline, progress, role_id, expected=None):
    """先读连续帧，遇到缺口才补取。读帧和确认的失败交给场景判断是否正在排水。"""
    def step(op, **fields):
        return battle_step(bot.send, bot.wait, deadline, op, player, **fields)

    def check_stream(data):
        require(all(data[k] == progress[k] for k in ("roomId", "timelineId", "generation")),
                "房间、时间线或连接代次变化")

    result = step("battle.frames")
    if not result["ok"] and result["error"]["code"] == "frame_gap":
        gap = step("battle.catchup")
        require(gap["ok"], f"补帧失败：{gap.get('error')}")
        check_stream(gap["data"])
        result = step("battle.frames")
    if not result["ok"]:
        return result, False
    batch = result["data"]
    check_stream(batch)
    last, found = check_frames(batch, progress["roomId"], role_id, progress["executedFrame"], expected)
    require(last > progress["executedFrame"], "未读到连续帧")
    confirmed = step("battle.confirm", args={"generation": batch["generation"], "executedFrame": last})
    if confirmed["ok"]:
        state = confirmed["data"]
        check_stream(state)
        require(state["receivedFrame"] >= state["executedFrame"] == last, "执行确认与本批末帧不符")
    return confirmed, found


def catch_up_entry(bot, player, room_id, role_id, deadline):
    progress = bot.request("battle.status", player=player, deadline=deadline)
    require(progress["roomId"] == room_id and progress["timelineId"], "入房时间线不符")
    target = progress["recoveryFrame"]
    require(target > 0, "预期在开战后接入")
    while progress["executedFrame"] < target or progress["receivedFrame"] < progress["sealedFrame"]:
        result, _ = consume_battle_batch(bot, player, deadline, progress, role_id)
        require(result["ok"], f"入房追帧失败：{result.get('error')}")
        progress = result["data"]
    return progress
