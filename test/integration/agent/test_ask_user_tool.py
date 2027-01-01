"""验证正式提问工具的模型 Schema 和多问题 checkpoint 载荷。"""

import json
import unittest

from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.utils.function_calling import convert_to_openai_tool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode
from langgraph.types import Command
from pydantic import ValidationError

from test.support.ask_user import ask_user


class AskUserToolTest(unittest.IsolatedAsyncioTestCase):
    """检查一个工具调用携带多个问题并分别接收答案。"""

    async def test_question_schema_and_interrupt_resume(self) -> None:
        """模型可见嵌套字段，恢复后保留不同问题各自的答案。"""
        schema = convert_to_openai_tool(ask_user)["function"]["parameters"]
        question_schema = schema["properties"]["questions"]["items"]
        self.assertEqual(set(question_schema["required"]), {"question_id", "question", "options"})
        self.assertEqual(question_schema["properties"]["question"]["description"], "需要用户回答的具体问题")
        options_schema = question_schema["properties"]["options"]
        self.assertEqual(options_schema["minItems"], 1)
        self.assertEqual(options_schema["maxItems"], 3)
        option_schema = options_schema["items"]
        self.assertEqual(set(option_schema["required"]), {"label", "value"})
        self.assertEqual(option_schema["properties"]["value"]["description"], "回答时使用的选项值")

        def question(count):
            return {
                "question_id": f"choice-{count}",
                "question": f"请从 {count} 个方案中选择",
                "options": [{"label": f"方案 {i}", "value": f"v{i}"} for i in range(count)],
            }

        for count in (0, 4):
            with self.subTest(count=count), self.assertRaises(ValidationError):
                ask_user.invoke({"questions": [question(count)]})

        questions = [question(count) for count in (1, 2, 3)]
        builder = StateGraph(MessagesState)
        builder.add_node("tools", ToolNode([ask_user]))
        builder.add_edge(START, "tools")
        builder.add_edge("tools", END)
        graph = builder.compile(checkpointer=InMemorySaver())
        config = {"configurable": {"thread_id": "ask-user-multiple-questions"}}
        await graph.ainvoke(
            {
                "messages": [
                    AIMessage(
                        content="",
                        tool_calls=[{"name": "ask_user", "args": {"questions": questions}, "id": "ask-1", "type": "tool_call"}],
                    )
                ]
            },
            config,
        )
        state = await graph.aget_state(config)
        self.assertEqual(len(state.interrupts), 1)
        self.assertEqual(state.interrupts[0].value, {"name": "ask_user", "questions": questions})
        self.assertFalse(any(isinstance(message, ToolMessage) for message in state.values["messages"]))

        answers = {item["question_id"]: item["options"][-1]["value"] for item in questions}
        await graph.ainvoke(Command(resume={state.interrupts[0].id: answers}), config)
        state = await graph.aget_state(config)
        self.assertEqual(state.interrupts, ())
        self.assertEqual(state.next, ())
        results = [message for message in state.values["messages"] if isinstance(message, ToolMessage)]
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].tool_call_id, "ask-1")
        self.assertEqual(json.loads(results[0].content), answers)


if __name__ == "__main__":
    unittest.main()
