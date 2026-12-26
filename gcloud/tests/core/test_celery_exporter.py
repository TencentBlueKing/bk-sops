import os
import runpy
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from blue_krill.encrypt.handler import EncryptHandler
from blueapps.contrib.encrypt import CIPHER_PREFIX
from cryptography.fernet import Fernet
from kombu import Connection
from kombu.pidbox import Mailbox, Node

import config


class WorkerControlReplyTest(unittest.TestCase):
    def test_worker_replies_in_json_without_changing_request_serializer(self):
        mailbox = Mailbox("celery", serializer="pickle")
        app = SimpleNamespace(control=SimpleNamespace(mailbox=mailbox))
        with patch.object(config, "celery_app", app):
            config._configure_worker_control_replies(sender=SimpleNamespace(app=app))
        channel = Mock()
        node = mailbox.Node("worker", channel=channel, handlers={"ping": lambda state: {"ok": "pong"}})
        with patch.object(mailbox, "_publish_reply") as publish:
            node.dispatch("ping", reply_to={"exchange": "reply", "routing_key": "exporter"}, ticket="ticket")
        publish.assert_called_once_with(
            {"worker": {"ok": "pong"}}, "reply", "exporter", "ticket", channel=channel, serializer="json"
        )
        self.assertEqual(mailbox.serializer, "pickle")

    def test_other_apps_keep_their_control_node(self):
        mailbox = Mailbox("other", serializer="pickle")
        other_app = SimpleNamespace(control=SimpleNamespace(mailbox=mailbox))
        config._configure_worker_control_replies(sender=SimpleNamespace(app=other_app))
        self.assertIs(mailbox.node_cls, Node)


class CeleryExporterTest(unittest.TestCase):
    def setUp(self):
        self.entry = Path(__file__).resolve().parents[3] / "bin" / "start_celery_exporter.py"
        self.password = "p@ss:/% ?#"
        self.env = {
            "RABBITMQ_USER": "user@team",
            "RABBITMQ_PASSWORD": self.password,
            "RABBITMQ_HOST": "rabbitmq.example.test",
            "RABBITMQ_PORT": "5672",
            "RABBITMQ_VHOST": "/test#1",
            "CELERY_EXPORTER_PORT": "5000",
            "CELERY_EXPORTER_QUEUE": "default  pipeline",
        }
        self.exporter = Mock()
        self.enterContext(patch.dict(sys.modules, celery_prometheus_exporter=self.exporter))

    def check_startup(self):
        with patch.dict(os.environ, self.env, clear=True):
            runpy.run_path(str(self.entry), run_name="__main__")
            self.exporter.main.assert_called_once_with()
            broker = Connection(os.environ["BROKER_URL"])
            self.assertEqual(broker.userid, "user@team")
            self.assertEqual(broker.password, self.password)
            self.assertEqual(broker.virtual_host, "/test#1")
            self.assertEqual(os.environ["DEFAULT_ADDR"], "0.0.0.0:5000")
            self.assertEqual(os.environ["QUEUE_LIST"], "default,pipeline")

    def test_plain(self):
        self.check_startup()

    def test_legacy_encrypted_password(self):
        key = Fernet.generate_key()
        handler = EncryptHandler(encrypt_cipher_type="FernetCipher", secret_key=key)
        self.env.update(
            BKPAAS_ENCRYPT_SECRET_KEY=key.decode(),
            BKPAAS_ENCRYPTED_ENV_KEYS="RABBITMQ_PASSWORD",
            RABBITMQ_PASSWORD=CIPHER_PREFIX + handler.encrypt(self.password),
        )
        self.check_startup()

    def test_kms_password(self):
        self.env.pop("RABBITMQ_PASSWORD")
        self.env["BKPAAS_KMS_ENABLED"] = "true"
        with patch("blueapps.contrib.encrypt.load_kms_environment", return_value={"RABBITMQ_PASSWORD": self.password}):
            self.check_startup()

    def test_missing_decryption_metadata_does_not_start_exporter(self):
        self.env["RABBITMQ_PASSWORD"] = CIPHER_PREFIX + "ciphertext"
        with patch.dict(os.environ, self.env, clear=True), self.assertRaisesRegex(RuntimeError, "RABBITMQ_PASSWORD"):
            runpy.run_path(str(self.entry), run_name="__main__")
        self.exporter.main.assert_not_called()

    def test_invalid_exporter_settings_do_not_silently_disable_queue_metrics(self):
        for name, values in (
            ("CELERY_EXPORTER_PORT", (None, "", "abc", "0", "65536")),
            ("CELERY_EXPORTER_QUEUE", (None, "", "  ")),
        ):
            for value in values:
                with self.subTest(name=name, value=value), patch.dict(os.environ, self.env, clear=True):
                    if value is None:
                        os.environ.pop(name)
                    else:
                        os.environ[name] = value
                    with self.assertRaisesRegex(RuntimeError, name):
                        runpy.run_path(str(self.entry), run_name="__main__")
                    self.exporter.main.assert_not_called()
