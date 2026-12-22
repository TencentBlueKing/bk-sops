"""Launch the pipeline metrics exporter without putting broker credentials in argv."""

import os
from urllib.parse import quote

from blueapps.contrib.encrypt import CIPHER_PREFIX, decrypt_encrypted_environment
from kombu.utils.url import as_url


def main():
    decrypt_encrypted_environment()
    env = os.environ
    for name in ("RABBITMQ_USER", "RABBITMQ_PASSWORD", "RABBITMQ_HOST", "RABBITMQ_PORT", "RABBITMQ_VHOST"):
        if not env.get(name) or env[name].startswith(CIPHER_PREFIX):
            raise RuntimeError(f"Missing or encrypted RabbitMQ setting: {name}")

    port = env.get("CELERY_EXPORTER_PORT", "")
    if not port.isdecimal() or not 1 <= int(port) <= 65535:
        raise RuntimeError("Missing or invalid CELERY_EXPORTER_PORT")
    queues = env.get("CELERY_EXPORTER_QUEUE", "").split()
    if not queues:
        raise RuntimeError("Missing or empty CELERY_EXPORTER_QUEUE")

    # Exporter 在导入时读取默认配置。仅在当前进程内设置，避免 Shell 展开或打印密码。
    env["BROKER_URL"] = as_url(
        "amqp",
        host=env["RABBITMQ_HOST"],
        port=env["RABBITMQ_PORT"],
        user=env["RABBITMQ_USER"],
        password=env["RABBITMQ_PASSWORD"],
        path=quote(env["RABBITMQ_VHOST"], safe=""),
    )
    env["DEFAULT_ADDR"] = "0.0.0.0:" + port
    env["QUEUE_LIST"] = ",".join(queues)

    from celery_prometheus_exporter import main as run_exporter

    run_exporter()


if __name__ == "__main__":
    main()
