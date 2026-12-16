"""Model transcription at parse (design §5): page splitting and the agent boundary,
run hermetically with pydantic-ai's TestModel."""
from django.test import SimpleTestCase, override_settings
from pydantic_ai.models.test import TestModel

from apps.prompts.agents import TranscriptTruncated, split_pages, transcribe_pages, transcription_model_name


class SplitPagesTests(SimpleTestCase):
    def test_splits_on_page_marks(self):
        text = "<<<PAGE 1>>>\nHemoglobin 9.1 g/dL\n\n<<<PAGE 2>>>\nPlatelets 140 K/uL\n"
        assert split_pages(text) == ["Hemoglobin 9.1 g/dL", "Platelets 140 K/uL"]

    def test_no_marks_is_one_page(self):
        assert split_pages("  Sodium 140 mmol/L \n") == ["Sodium 140 mmol/L"]

    def test_empty_is_no_pages(self):
        assert split_pages("") == [] and split_pages("  \n") == []

    def test_an_empty_page_keeps_its_place(self):
        assert split_pages("<<<PAGE 1>>>\nA\n<<<PAGE 2>>>\n<<<PAGE 3>>>\nC") == ["A", "", "C"]

    def test_markdown_fences_are_dropped(self):
        assert split_pages("```text\n<<<PAGE 1>>>\nTSH | 2.1\n```") == ["TSH | 2.1"]


class TranscribeAgentTests(SimpleTestCase):
    def test_sends_the_original_and_returns_pages(self):
        model = TestModel(custom_output_text="<<<PAGE 1>>>\nTSH | 2.1 | mIU/L\n<<<PAGE 2>>>\nFree T4 | 1.2 | ng/dL")
        pages = transcribe_pages({"data": b"%PDF-1.4 x", "media_type": "application/pdf"}, model=model)
        assert pages == ["TSH | 2.1 | mIU/L", "Free T4 | 1.2 | ng/dL"]

    def test_a_transcript_cut_at_the_token_limit_is_rejected(self):
        # Partial text would classify as if complete; raising lets the parse fall back to OCR.
        from pydantic_ai.messages import ModelResponse, TextPart
        from pydantic_ai.models.function import AgentInfo, FunctionModel

        def cut(messages, info: AgentInfo):
            return ModelResponse(parts=[TextPart("<<<PAGE 1>>>\nTSH | 2.")], finish_reason="length")

        with self.assertRaises(TranscriptTruncated):
            transcribe_pages({"data": b"%PDF-1.4 x", "media_type": "application/pdf"}, model=FunctionModel(cut))

    @override_settings(LLM_PROVIDER="anthropic", LLM_MODEL="claude-opus-5", PARSE_TRANSCRIBE_MODEL="")
    def test_model_follows_the_deployment(self):
        assert transcription_model_name() == "claude-opus-5"

    @override_settings(LLM_PROVIDER="gemini", LLM_MODEL="gemini-2.5-flash", PARSE_TRANSCRIBE_MODEL="gemini-2.5-pro")
    def test_transcribe_model_overrides_within_the_provider(self):
        assert transcription_model_name() == "gemini-2.5-pro"
