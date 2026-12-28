#!/bin/bash
set -e

# 从环境变量读取重启间隔（秒），默认 7 天
RESTART_INTERVAL=${CELERY_RESTART_INTERVAL:-604800}

# 随机偏移百分比，默认 10%（表示 ±10% 的随机偏移）
RESTART_RANDOM_PERCENT=${CELERY_RESTART_RANDOM_PERCENT:-10}

# 发布退出时，只通知当前子进程。timeout 会把 TERM 转发给 Celery。
STOPPING=0
CHILD_PID=
shutdown() {
    STOPPING=1
    if [[ -n "$CHILD_PID" ]]; then
        trap '' TERM
        kill -TERM "$CHILD_PID" 2>/dev/null || true
        wait "$CHILD_PID" || true
        exit 0
    fi
}
trap shutdown TERM

# Bash 等待前台命令时会推迟执行 trap，改用可被信号中断的 wait。
run_child() {
    local status=0
    if (( STOPPING )); then
        exit 0
    fi
    "$@" &
    CHILD_PID=$!
    # 覆盖子进程启动到保存 PID 之间收到 TERM 的情况。
    if (( STOPPING )); then
        shutdown
    fi
    wait "$CHILD_PID" || status=$?
    CHILD_PID=
    return "$status"
}

echo "[$(date)] Celery auto-restart wrapper started"
echo "[$(date)] Base restart interval: ${RESTART_INTERVAL} seconds"
echo "[$(date)] Random offset: ±${RESTART_RANDOM_PERCENT}%"
echo "[$(date)] Celery args: $*"
echo "[$(date)] First startup: immediate (no initial delay)"

while true; do
    # 计算本次重启的随机间隔
    # 随机偏移范围：-RESTART_RANDOM_PERCENT% 到 +RESTART_RANDOM_PERCENT%
    RANDOM_OFFSET_RANGE=$((RESTART_INTERVAL * RESTART_RANDOM_PERCENT / 100))
    # 生成 -RANDOM_OFFSET_RANGE 到 +RANDOM_OFFSET_RANGE 的随机数
    RANDOM_OFFSET=$((RANDOM % (2 * RANDOM_OFFSET_RANGE + 1) - RANDOM_OFFSET_RANGE))
    ACTUAL_INTERVAL=$((RESTART_INTERVAL + RANDOM_OFFSET))

    # 确保间隔不小于 1 小时
    if [ $ACTUAL_INTERVAL -lt 3600 ]; then
        ACTUAL_INTERVAL=3600
    fi

    echo "[$(date)] Starting celery worker..."
    echo "[$(date)] This cycle restart interval: ${ACTUAL_INTERVAL} seconds (base: ${RESTART_INTERVAL}, offset: ${RANDOM_OFFSET})"

    # 使用 timeout 命令限制运行时间
    # --foreground: timeout 只向受管的 Celery 进程转发信号
    # --kill-after=600: 如果 TERM 信号无效，600秒后强制 KILL
    EXIT_CODE=0
    run_child timeout --foreground --kill-after=600 "${ACTUAL_INTERVAL}s" \
        celery "$@" || EXIT_CODE=$?

    if [ $EXIT_CODE -eq 124 ]; then
        # 124 是 timeout 的正常退出码
        echo "[$(date)] Worker reached restart interval, restarting..."
    elif [ $EXIT_CODE -eq 0 ]; then
        echo "[$(date)] Worker exited normally, restarting..."
    else
        echo "[$(date)] Worker exited with error code $EXIT_CODE, waiting 10s before restart..."
        run_child sleep 10
    fi

    # 短暂延迟，避免频繁重启
    run_child sleep 2
done
