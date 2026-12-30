"""保存不含堆栈、请求正文或参数值的 JUnit 报告，拒绝真实服务测试意外跳过。"""

import os
import sys
from collections import Counter
from pathlib import Path
from xml.etree import ElementTree as ET


def summarize(source, suite, options, destination):
    result = ET.Element("testsuite", name=suite)
    durations = []
    seen = Counter()
    counts = {"tests": 0, "skipped": 0, "failures": 0, "errors": 0}
    for case in ET.parse(source).iter("testcase"):
        counts["tests"] += 1
        name = case.get("name", "").partition("[")[0]
        cls = case.get("classname", "")
        seen[cls, name] += 1
        if seen[cls, name] > 1:
            name += f" #{seen[cls, name]}"
        seconds = float(case.get("time", 0))
        durations.append((seconds, f"{cls}.{name}"))
        clean = ET.SubElement(result, "testcase", name=name, classname=cls, time=str(seconds))
        for tag, key in (("error", "errors"), ("failure", "failures"), ("skipped", "skipped")):
            if case.find(tag) is not None:
                counts[key] += 1
                ET.SubElement(clean, tag)
    if destination:
        directory = Path(destination)
        directory.mkdir(parents=True, exist_ok=True)
        result.attrib.update({k: str(v) for k, v in counts.items()})
        result.set("time", str(sum(t for t, _ in durations)))
        ET.ElementTree(result).write(directory / f"{suite}.xml", encoding="utf-8", xml_declaration=True)
        details = [option for option in options if option.startswith(("--ignore=", "--deselect="))]
        details += [f"{seconds:.3f}s {name}" for seconds, name in sorted(durations, reverse=True)[:15]]
        (directory / f"{suite}.txt").write_text("\n".join(details) + "\n", encoding="utf-8")
    return counts


def main(suite, source, *options):
    counts = summarize(source, suite, options, os.getenv("TEST_REPORT_DIR"))
    print(suite, counts)
    if not counts["tests"] or counts["failures"] or counts["errors"]:
        return 1
    return int(suite not in {"unit", "offline"} and counts["skipped"] > 0)


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
