# 单租户从蓝鲸 7.2 升级时切换 IAM

保留原来的 V3 服务、模型、授权和回调配置。使用默认租户，保持 `BKPAAS_MULTI_TENANT_MODE=false`。多租户模式只支持 V4。

## 发布时改哪个变量

在 `default`、`api`、`callback`、`pipeline` 四个模块设置相同的值，重新部署同一个包。等所有模块切完再恢复流量。

| 时机 | 设置 | 发布行为 |
| --- | --- | --- |
| 先升级标准运维 | `BKAPP_IAM_VERSION=v3` | 继续使用 7.2 的 IAM V3 策略，跳过 V4 模型注册 |
| IAM 完成历史授权迁移后 | `BKAPP_IAM_VERSION=v4` | 只读检查已存在的 V4 模型。系统完全不存在时才初始化模型，不能代替历史授权迁移 |
| 刚切到 V4 就发现不可用 | 改回 `BKAPP_IAM_VERSION=v3` | 重新使用原来的 V3 权限，无需回退数据库或执行补偿脚本 |

从 V3 切到 V4 请显式设置 `v4`。未设置变量的存量环境沿用原有 V4 发布流程。鉴权失败不会自动切换版本。回退仅用于发布后立即恢复服务，切换期间的授权变更不会同步回 V3。

## 升级前检查

- V3 沿用平台应用身份和原有地址。配置过 `BK_IAM_APIGW_HOST` 时优先用它，地址需包含网关环境路径。走内网直连时沿用 `BK_IAM_V3_INNER_HOST` 或 `BK_IAM_HOST`，以及 `BKAPP_SOPS_PAAS_ESB_HOST` 或 `BK_COMPONENT_API_URL`。两者不齐时使用平台网关模板生成的 `bk-iam` 地址。
- 仅当 7.2 使用独立应用身份或系统 ID 时，保留对应的 `BKAPP_SOPS_IAM_APP_CODE`、`BKAPP_SOPS_IAM_APP_SECRET_KEY` 和 `BKAPP_BK_IAM_SYSTEM_ID`。
- 切到 V4 前确认没有开启 `BK_IAM_SKIP` 或 `BKAPP_IAM_SKIP`。发布会检查应用、回调地址、资源层级、操作绑定和内置角色权限。如果检查失败，按日志修正 IAM 模型后再发版。跳过模型检查不会关闭运行时鉴权。

## 发布后抽查

用普通用户查看原项目、自己的任务和无权访问的任务，再检查公共流程能否在指定项目创建任务、无权限时能否跳转申请。切回 V3 时用同一用户和原有资源复查。
