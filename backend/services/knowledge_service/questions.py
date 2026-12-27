"""知识库问题生成与描述建议。"""

import json
import textwrap


def build_sample_questions_user_message(name: str, files_info: list[dict[str, str]], count: int) -> str:
    """构造携带文件列表（最多展示 20 条）的生成请求消息。"""
    files_text = "\n".join([f"- {file_info['filename']} ({file_info['type']})" for file_info in files_info[:20]])
    file_count_text = f"（共{len(files_info)}个文件）" if len(files_info) > 20 else ""

    return textwrap.dedent(f"""请为知识库\"{name}\"生成{count}个测试问题。

        知识库文件列表{file_count_text}：
        {files_text}

        请根据这些文件的名称和类型，生成{count}个有价值的测试问题。""")


def parse_sample_questions_content(content: str) -> list[str]:
    """解析模型返回内容（可带代码围栏）中的问题列表。"""
    if "```json" in content:
        json_start = content.find("```json") + 7
        json_end = content.find("```", json_start)
        if json_end == -1:
            raise ValueError("AI返回的JSON代码块不完整")
        content = content[json_start:json_end].strip()
    elif "```" in content:
        json_start = content.find("```") + 3
        json_end = content.find("```", json_start)
        if json_end == -1:
            raise ValueError("AI返回的代码块不完整")
        content = content[json_start:json_end].strip()

    questions_data = json.loads(content)
    questions = questions_data.get("questions", []) if isinstance(questions_data, dict) else []
    if not questions or not isinstance(questions, list):
        raise ValueError("AI返回的问题格式不正确")
    return questions
