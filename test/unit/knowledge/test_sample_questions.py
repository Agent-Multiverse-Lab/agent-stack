"""知识库样例问题的提示输入和模型响应边界。"""

import pytest

from backend.services.knowledge_service.questions import build_sample_questions_user_message, parse_sample_questions_content


def test_prompt_exposes_only_first_twenty_files_but_reports_full_count():
    files = [{"filename": f"report-{index}.txt", "type": "text"} for index in range(1, 23)]

    prompt = build_sample_questions_user_message("周报", files, 3)

    assert "周报" in prompt and "3个测试问题" in prompt
    assert "共22个文件" in prompt
    assert [line.strip() for line in prompt.splitlines() if line.strip().startswith("- ")] == [f"- report-{index}.txt (text)" for index in range(1, 21)]
    assert "共20个文件" not in build_sample_questions_user_message("周报", files[:20], 3)


@pytest.mark.parametrize("template", ["%s", "说明\n```json\n%s\n```\n结束", "```\n%s\n```"])
def test_questions_preserve_order_across_supported_response_wrappers(template):
    response = template % '{"questions": ["如何查阅？", "谁负责？"]}'
    assert parse_sample_questions_content(response) == ["如何查阅？", "谁负责？"]


@pytest.mark.parametrize("response", ["[]", "{}", '{"questions": []}', '{"questions": "一个问题"}'])
def test_model_must_return_a_nonempty_question_list(response):
    with pytest.raises(ValueError, match="问题格式"):
        parse_sample_questions_content(response)


@pytest.mark.parametrize("prefix", ["```json", "```"])
def test_unclosed_code_fences_are_not_accepted_as_complete_answers(prefix):
    with pytest.raises(ValueError, match="代码块不完整"):
        parse_sample_questions_content(prefix + '\n{"questions": ["问题"]}')
