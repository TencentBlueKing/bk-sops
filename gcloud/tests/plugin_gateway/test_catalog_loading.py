import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import MagicMock, patch

from django.test import RequestFactory, TestCase, override_settings
from redis.exceptions import ConnectionError
from requests import HTTPError

from gcloud.plugin_gateway.models import PluginGatewaySourceConfig
from gcloud.plugin_gateway.services.catalog import PluginGatewayCatalogService as Catalog
from plugin_service import env
from plugin_service.plugin_client import PluginServiceApiClient as Client


def entry(code, category=None, deployed=True):
    return {
        "plugin": {"code": code, "name": "Name " + code, "tag_info": {"code_name": category} if category else None},
        "deployed_statuses": {env.APIGW_ENVIRONMENT: {"deployed": deployed}},
        "profile": {"unused": True},
    }


def page(items, total=None):
    return {"result": True, "data": {"plugins": items, "count": len(items) if total is None else total}}


@override_settings(redis_inst=None)
@patch.object(env, "USE_PLUGIN_SERVICE", "1")
class CatalogLoadingTest(TestCase):
    @patch("gcloud.plugin_gateway.services.catalog.PluginServiceApiClient")
    @patch("gcloud.plugin_gateway.services.catalog.get_current_tenant_id")
    def test_plugin_reference_and_schema_are_tenant_scoped(self, tenant, client):
        code = "tenant-cache-test"
        client.return_value.get_detail.side_effect = [{"result": True, "data": {"tenant": name}} for name in ("a", "b")]
        with patch.object(Catalog, "_get_third_party_plugin_entries", return_value=[]) as entries:
            for name in ("a", "b", "a"):
                tenant.return_value = name
                self.assertIsNone(Catalog._get_third_party_plugin_reference(code))
                self.assertEqual(Catalog._get_plugin_detail_schema(code, "1")["tenant"], name)
            self.assertEqual(entries.call_count, 2)
            self.assertEqual(client.call_count, 2)
            client.assert_called_with(code, tenant_id="b")

    def query(self, **params):
        request = RequestFactory().get("/", dict(plugin_source="third_party", **params))
        result = Catalog.get_plugin_list(request)
        self.assertEqual(result["total"], len(result["apis"]))
        return [p["id"] for p in result["apis"]]

    @patch.object(Client, "get_plugin_detail_list")
    @patch.object(Catalog, "_get_plugin_meta")
    def test_filter_before_meta_preserves_untagged_fallback_and_all(self, meta, batch):
        batch.return_value = page([entry("b", "JOB"), entry("a"), entry("c", "CMDB"), entry("d", "JOB", False)])
        meta.return_value = {"versions": ["2", "1"], "group": "JOB"}
        self.assertEqual(self.query(category="JOB"), ["a", "b"])
        self.assertCountEqual([c[0][0] for c in meta.call_args_list], ["a", "b"])
        meta.reset_mock()
        self.assertEqual(self.query(category="all", key=" NAME C  "), ["c"])
        meta.assert_called_once_with("c", "default", listing=True)
        self.assertEqual(self.query(category="CMDB"), ["c"])
        self.assertEqual(self.query(), ["a", "b", "c"])

    @patch.object(Catalog, "THIRD_PARTY_LIST_PAGE_SIZE", 2)
    @patch.object(Client, "get_plugin_detail_list")
    @patch.object(Catalog, "_get_third_party_plugin_entries")
    def test_bad_batch_falls_back_without_publishing_partial_page(self, original, batch):
        original.return_value = [{"code": "legacy", "name": "Legacy"}]
        first = page([entry("a"), entry("b")], 3)
        for last in [page([], 3), page([entry("a")], 3), page([entry("c")], 4), {"result": False}, page([{}], 3)]:
            batch.side_effect = [first, last]
            with self.assertLogs("root", level="WARNING"):
                self.assertEqual(Catalog._get_catalog_entries(), original.return_value)
        self.assertEqual(original.call_count, 5)
        batch.side_effect = [first, page([entry("c")], 3)]
        self.assertEqual([x["code"] for x in Catalog._get_catalog_entries()], ["a", "b", "c"])
        self.assertEqual(batch.call_args[1]["offset"], 2)

    @patch.object(Client, "get_plugin_detail_list")
    @patch.object(Catalog, "_get_plugin_meta", return_value={"versions": ["1"]})
    def test_shared_snapshot_excludes_profile_and_rechecks_blacklist(self, meta, batch):
        redis = MagicMock()
        cache = {}
        redis.get.side_effect = cache.get
        redis.setex.side_effect = lambda k, ttl, v: cache.update({k: v})
        batch.return_value = page([entry("a", "A"), entry("b", "B")])
        with self.settings(redis_inst=redis):
            with ThreadPoolExecutor(max_workers=5) as pool:
                lists = list(pool.map(lambda _: Catalog._get_catalog_entries(), range(10)))
            self.assertTrue(all(items == lists[0] for items in lists))
            self.assertEqual(self.query(category="A"), ["a"])
            PluginGatewaySourceConfig.objects.create(source_key="test", display_name="Test", do_not_open_list=["a"])
            self.assertEqual(self.query(), ["b"])
        self.assertEqual(batch.call_count, 1)
        self.assertEqual(redis.setex.call_args[0][1], 60)
        self.assertEqual(json.loads(next(iter(cache.values()))), [entry("a", "A")["plugin"], entry("b", "B")["plugin"]])

    @patch.object(Client, "get_plugin_detail_list", return_value=page([entry("ok")]))
    def test_cache_failure_does_not_replay_or_drop_query(self, batch):
        redis = MagicMock()
        redis.get.return_value = None
        redis.setex.side_effect = ConnectionError()
        with self.settings(redis_inst=redis), self.assertLogs("root", level="WARNING"):
            self.assertEqual(Catalog._get_catalog_entries(), [entry("ok")["plugin"]])
            redis.get.side_effect = ConnectionError()
            self.assertEqual(Catalog._get_catalog_entries(), [entry("ok")["plugin"]])
        self.assertEqual(batch.call_count, 2)

    @patch.object(Catalog, "_get_plugin_meta")
    def test_concurrent_requests_share_only_pending_meta(self, meta):
        release = Event()
        meta.side_effect = lambda *args, **kwargs: release.wait(5)
        first = Catalog._submit_plugin_meta("a")
        try:
            self.assertIs(first, Catalog._submit_plugin_meta("a"))
            with patch("gcloud.plugin_gateway.services.catalog.get_current_tenant_id", return_value="tenant-b"):
                other = Catalog._submit_plugin_meta("a")
                self.assertIsNot(first, other)
        finally:
            release.set()
        self.assertTrue(first.result(timeout=5))
        self.assertTrue(other.result(timeout=5))
        self.assertEqual(meta.call_count, 2)

    @patch.object(env, "BKAPP_INVOKE_PAAS_RETRY_NUM", 3)
    @patch("plugin_service.plugin_client.requests.get")
    def test_only_list_skips_definitive_errors(self, get):
        response = get.return_value
        response.raise_for_status.side_effect = HTTPError()
        for status, options, expected in [
            (404, Catalog._LIST_REQUEST_OPTIONS, 1),
            (404, {}, 3),
            (429, Catalog._LIST_REQUEST_OPTIONS, 3),
            (503, Catalog._LIST_REQUEST_OPTIONS, 3),
        ]:
            get.reset_mock()
            response.status_code = status
            self.assertIs(Client._request_api_and_error_retry("http://example.com", "get", **options), response)
            self.assertEqual(get.call_count, expected)
            self.assertNotIn("non_retry_statuses", get.call_args[1])
