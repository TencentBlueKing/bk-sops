-- 将原始 Span 的 name 和各属性展开到 task_spans，保留数值类型。
-- 输入需包含同一批执行的全部日期。按任务完成时间分桶，不能预先按节点开始日期裁剪。
-- branch_inferred 为布尔列，旧记录映射为 NULL。仅明确无拓扑推断时计入严格工时。
-- 同一执行仅返回一行。统计端以 app_code、tenant_id、execution_id 为唯一键覆盖写入。
WITH summaries AS (
    SELECT DISTINCT app_code, tenant_id, execution_id, finish_time_ms, upstream_trace_id,
           upstream_span_id, agent_code, executor, task_status, data_completeness,
           effective_duration_ms, node_count, branch_inferred
    FROM task_spans WHERE name = 'async_task.execution'
), totals AS (
    SELECT app_code, tenant_id, execution_id, COUNT(*) AS versions,
           MAX(finish_time_ms) AS finished, MAX(upstream_trace_id) AS upstream_trace_id,
           MAX(upstream_span_id) AS upstream_span_id, MAX(agent_code) AS agent_code,
           MAX(executor) AS executor, MAX(task_status) AS task_status,
           MAX(data_completeness) AS quality, MAX(effective_duration_ms) AS duration_ms,
           MAX(node_count) AS expected,
           MAX(CASE WHEN branch_inferred = FALSE THEN 1 ELSE 0 END) AS verified
    FROM summaries GROUP BY app_code, tenant_id, execution_id
), received AS (
    SELECT app_code, tenant_id, execution_id, COUNT(DISTINCT node_execution_id) AS actual
    FROM task_spans WHERE name IN ('async_task.execution', 'async_task.node.execution')
    GROUP BY app_code, tenant_id, execution_id
)
SELECT r.app_code, r.tenant_id, r.execution_id, t.finished, t.agent_code, t.executor,
       t.upstream_trace_id, t.upstream_span_id, r.actual, t.expected,
       CASE WHEN t.versions IS NULL THEN 'pending'
            WHEN t.versions > 1 THEN 'conflict'
            WHEN t.expected <> r.actual THEN 'partial'
            WHEN t.task_status <> 'FINISHED' THEN 'revoked'
            ELSE t.quality END AS result,
       CASE WHEN t.versions = 1 AND t.expected = r.actual AND t.task_status = 'FINISHED'
                 AND t.quality = 'complete' AND t.verified = 1
                 AND t.agent_code IS NOT NULL AND t.executor IS NOT NULL
                 AND t.upstream_trace_id IS NOT NULL AND t.upstream_span_id IS NOT NULL
            THEN t.duration_ms END AS agent_duration_ms
FROM received r LEFT JOIN totals t USING (app_code, tenant_id, execution_id);
