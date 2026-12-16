import base64
from unittest.mock import MagicMock, patch

import frappe
import requests
from frappe.tests import IntegrationTestCase
from frappe.utils.password import set_encrypted_password

from aqarpro.ai import gateway
from aqarpro.tests.factory import make_org
from aqarpro.utils.errors import AqarUnavailableError

OPENROUTER = gateway.Provider(
	"openai-compatible", "https://openrouter.ai/api/v1", "openai/gpt-4o-mini", "sk-test"
)
OPENAI = gateway.Provider("openai-compatible", "https://api.openai.com/v1", "gpt-4o-mini", "sk-test")
TOOL = {"type": "function", "function": {"name": "save_property", "parameters": {"type": "object"}}}


def _response(status: int = 200, body: dict | None = None) -> MagicMock:
	response = MagicMock(status_code=status)
	response.json.return_value = body or {}
	if status >= 400:
		response.raise_for_status.side_effect = requests.HTTPError(str(status))
	return response


class TestGatewayChat(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		# added before super() so it runs after the class rollback; resolve_provider caches settings in Redis
		cls.addClassCleanup(frappe.clear_document_cache, "Aqar Platform Settings", "Aqar Platform Settings")
		super().setUpClass()

	def setUp(self):
		patcher = patch("aqarpro.ai.gateway.requests.post")
		self.post = patcher.start()
		self.addCleanup(patcher.stop)

	def _sent(self) -> tuple[str, dict]:
		call = self.post.call_args
		return call.args[0], call.kwargs["json"]

	def test_platform_provider_ignores_org_connector(self):
		org, _owner = make_org()
		connector = frappe.get_doc(
			{
				"doctype": "Aqar Connector Config",
				"organization": org,
				"connector_type": "OpenAI / LLM",
				"is_active": 1,
				"api_key": "sk-org",
				"account_identifier": "org/model",
			}
		).insert(ignore_permissions=True)
		self.assertTrue(connector.name)
		frappe.db.set_single_value(
			"Aqar Platform Settings",
			{
				"ai_provider": "openai-compatible",
				"ai_base_url": "https://openrouter.ai/api/v1/",
				"ai_model": "platform/model",
			},
		)
		set_encrypted_password(
			"Aqar Platform Settings", "Aqar Platform Settings", "sk-platform", "ai_api_key"
		)
		provider = gateway.platform_provider()
		self.assertEqual(
			(provider.base_url, provider.model, provider.api_key),
			("https://openrouter.ai/api/v1", "platform/model", "sk-platform"),
		)
		self.assertEqual(gateway.resolve_provider(org).api_key, "sk-org")

	def test_chat_sends_tools_and_openrouter_privacy(self):
		message = {"role": "assistant", "content": None, "tool_calls": [{"id": "c1"}]}
		self.post.return_value = _response(
			body={"choices": [{"message": message}], "usage": {"prompt_tokens": 7}}
		)
		out, usage = gateway.chat(
			OPENROUTER, [{"role": "user", "content": "villa"}], tools=[TOOL], timeout=12
		)
		url, payload = self._sent()
		self.assertEqual((out, usage), (message, {"prompt_tokens": 7}))
		self.assertTrue(url.endswith("/chat/completions"))
		self.assertEqual(payload["tools"], [TOOL])
		self.assertEqual(payload["tool_choice"], "auto")
		self.assertEqual(payload["provider"], {"data_collection": "deny"})
		self.assertEqual(self.post.call_args.kwargs["timeout"], 12)

	def test_chat_omits_provider_for_other_hosts(self):
		self.post.return_value = _response(
			body={"choices": [{"message": {"role": "assistant", "content": "ok"}}]}
		)
		gateway.chat(OPENAI, [{"role": "user", "content": "hi"}])
		_url, payload = self._sent()
		self.assertNotIn("provider", payload)
		self.assertNotIn("tools", payload)

	def test_chat_429_raises_unavailable(self):
		self.post.return_value = _response(status=429)
		with self.assertRaises(AqarUnavailableError):
			gateway.chat(OPENROUTER, [{"role": "user", "content": "hi"}])

	def test_json_chat_denies_data_collection_on_openrouter(self):
		body = {"choices": [{"message": {"content": '{"agency_name": "Gulf Homes"}'}}]}
		self.post.return_value = _response(body=body)
		out, _usage = gateway._chat_json(OPENROUTER, "Extract.", {"text": "Gulf Homes"})
		self.assertEqual(out, {"agency_name": "Gulf Homes"})
		self.assertEqual(self._sent()[1]["provider"], {"data_collection": "deny"})

	def test_transcribe_returns_text(self):
		self.post.return_value = _response(body={"text": " ثلاث غرف في لوسيل ", "usage": {"seconds": 4}})
		text = gateway.transcribe(OPENROUTER, b"OggS-voice", "audio/ogg; codecs=opus", "openai/whisper-1")
		url, payload = self._sent()
		self.assertEqual(text, "ثلاث غرف في لوسيل")
		self.assertTrue(url.endswith("/audio/transcriptions"))
		self.assertEqual(payload["model"], "openai/whisper-1")
		expected_audio = {"data": base64.b64encode(b"OggS-voice").decode(), "format": "ogg"}
		self.assertEqual(payload["input_audio"], expected_audio)
		self.assertEqual(payload["provider"], {"data_collection": "deny"})

	def test_log_call_writes_zero_credit_log(self):
		org, owner = make_org()
		usage = {"prompt_tokens": 120, "completion_tokens": 30}
		gateway.log_call(org, owner, "whatsapp-assistant", OPENROUTER, usage, "succeeded")
		log = frappe.get_last_doc("Aqar AI Request Log", filters={"organization": org})
		self.assertEqual(
			(log.kind, log.credits, log.status, log.model, log.prompt_tokens, log.completion_tokens),
			("whatsapp-assistant", 0, "succeeded", "openai/gpt-4o-mini", 120, 30),
		)
