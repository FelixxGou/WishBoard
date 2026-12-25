"""Render a WishBoard review from JSON. Rendering never records approval."""

import argparse
from datetime import datetime, timezone
import html
import json
from pathlib import Path
import sys

from requirements_check import fingerprint, read_json


def cell(value):
    if isinstance(value, (list, dict)):
        value = json.dumps(value, ensure_ascii=False)
    return html.escape(str(value), quote=False).replace("|", "&#124;").replace("\n", "<br>")


def table(rows, keys):
    return ["| " + " | ".join(keys.values()) + " |", "|" + "---|" * len(keys)] + [
        "| " + " | ".join(cell(row.get(k, "")) for k in keys) + " |" for row in rows]


LABELS = {
    "mpn": "型号", "manufacturer": "厂商", "package": "封装", "lcsc": "立创编号",
    "output": "输出", "port": "声孔", "interface": "接口", "capacity_mah": "容量 (mAh)",
    "form_factor": "形态", "function": "功能", "impedance": "阻抗", "rated_power": "额定功率",
    "bom": "设计 BOM", "pinout": "引脚", "schematic": "原理图", "schematic_check": "原理图检查",
    "rules": "板级规则", "placement": "布局", "routing": "布线", "pcb_check": "PCB 检查",
    "fabrication": "生产文件", "changes": "变更字段", "requirements": "关联需求",
    "tasks": "影响任务", "refs": "影响位号", "draft_changes": "草稿修改",
    "previous_questions": "上版问题", "source_issues": "资料待核对", "release": "解除指定",
}


def fields(items):
    return "  ·  ".join(f"{LABELS.get(k, k)} {v}" for k, v in items.items())


def sections(data, impact=None):
    """Build ordered sections shared by the desktop window and the archived review."""
    if "delivery_sections" in data:
        for heading, rows in data["delivery_sections"]:
            yield heading, rows
        return
    if "requirements" in data:
        yield "项目目标", [("目标", data["goal"])]
        for item in data["requirements"]:
            rows = [("要求", item["statement"]), ("验收", item["acceptance"])]
            for rule in item.get("hardware", []):
                count = "至少 1" if rule["count"] is None else str(rule["count"])
                info = [rule["role"] + " × " + count]
                if rule.get("same_model"):
                    info.append("同一型号")
                if rule["attributes"]:
                    info.append(fields(rule["attributes"]))
                rows.append(("器件", "  ·  ".join(info)))
            yield "   ".join((item["id"], item["category"], item["priority"])), rows
        for control in data.get("controls", []):
            yield "按键   " + control["role"], [
                (state, "  ·  ".join(f"{gesture} → {value}" for gesture, value in actions.items()))
                for state, actions in control["actions"].items()]
        for name, label in (("notes", "备注"), ("open_questions", "待确认")):
            if data[name]:
                yield label, [(str(i), note) for i, note in enumerate(data[name], 1)]
        impact = impact or {}
        changes = [(LABELS.get(key, key), "、".join(values)) for key, values in impact.items()
                   if values and key not in ("resulting_locks", "questions")]
        if changes:
            yield "变更与影响", changes
        locks = data.get("specified", {})
        if locks:
            yield "需求指定料", [(ref, fields(part)) for ref, part in locks.items()]
        retained = impact.get("resulting_locks", {})
        if retained != locks and retained:
            yield "确认后全部指定料", [(ref, fields(part)) for ref, part in retained.items()]
    else:
        if data["board_flow"]:
            yield "整板阶段", [(LABELS.get(k, k), v) for k, v in data["board_flow"].items()]
        for check in data.get("prototype_checks", []):
            yield "仅限样机   " + check["task_id"], [
                ("资料差异", check["issue"]), ("试制方案", check["decision"]),
                ("风险", check["risk"]), ("验证", check["verification"]),
                ("限制", "仍须解决资料问题才能发布生产 BOM。"), ("资料指纹", check["source_sha256"])]
        for task in data["tasks"]:
            rows = [("关联需求", "、".join(task["requirement_ids"])),
                    ("前置", "、".join(task["depends_on"]) or "无"),
                    ("交付", task["deliverable"]), ("验收", task["acceptance"])]
            rows.extend(("阻塞", reason) for reason in task["blockers"])
            yield task["id"] + "   " + task["title"], rows
        yield "版本依据", [("需求指纹", data["brief_sha256"])]
    yield "版本核对", [("内容指纹", fingerprint(data))]


def render(data, impact=None):
    if "requirements" in data or "tasks" in data:
        lines = ["# " + ("设计需求书" if "requirements" in data else "任务列表")]
        for heading, rows in sections(data, impact):
            lines.extend(["", "## " + cell(heading), ""])
            lines.extend("- **" + cell(label) + "**　" + cell(value) for label, value in rows)
        return "\n".join(lines) + "\n"
    elif "assignments" in data:
        lines = ["# 引脚分配", "", "位号指纹 " + data["placement_sha256"], ""]
        lines += table(data["assignments"], dict(ref="位号", pad="焊盘", function="功能",
                       net="网络", direction="方向"))
        lines += ["", "## 资料来源", ""] + table(data["devices"], dict(ref="位号", mpn="型号", source="依据"))
    else:
        raise ValueError("Expected a brief, plan or pin assignment")
    return "\n".join(lines + ["", "内容指纹 " + fingerprint(data), ""])


def review_window(window, title, project, sections_data):
    """Construct a modal review. Closing or Escape always means no decision."""
    import tkinter as tk
    from tkinter import font, ttk

    navy, ink, muted = "#142D42", "#16344B", "#496278"
    teal, light, paper = "#006D65", "#E2F4EF", "#F3F6F9"
    face = next((f for f in ("Microsoft YaHei UI", "Noto Sans CJK SC", "PingFang SC")
                 if f in font.families(window)), "TkDefaultFont")
    window.title("WishBoard   /   " + title)
    width, height = min(1060, window.winfo_screenwidth() - 60), min(800, window.winfo_screenheight() - 95)
    window.geometry(f"{width}x{height}+{(window.winfo_screenwidth()-width)//2}+{(window.winfo_screenheight()-height)//2}")
    window.minsize(min(width, 590), min(height, 390))
    window.configure(bg="white")
    answer = tk.BooleanVar(window, False)
    top = tk.Frame(window, bg=navy, padx=24, pady=15)
    top.pack(fill="x")
    tk.Label(top, text="WishBoard", fg="#8BE0CF", bg=navy, font=(face, 12, "bold")).pack(side="left")
    tk.Label(top, text=title, fg="white", bg=navy, font=(face, 16, "bold")).pack(side="left", padx=18)
    tk.Label(top, text=project, fg="#E1EAF1", bg=navy, font=(face, 10), anchor="e").pack(fill="x", expand=True)

    def accept():
        answer.set(True)
        window.quit()

    footer = tk.Frame(window, bg="white", padx=20, pady=14)
    footer.pack(side="bottom", fill="x")
    for label, callback, bg, fg in ((title, accept, teal, "white"), ("暂不通过", window.quit, paper, ink)):
        button = tk.Button(footer, text=label, command=callback, font=(face, 11, "bold"),
                           bg=bg, fg=fg, relief="flat", bd=0, cursor="hand2", padx=20, pady=9,
                           activebackground=light, activeforeground=teal)
        button.pack(side="right", padx=5)
    tk.Label(footer, text="仅审阅当前版本，关闭窗口将保留草稿。", anchor="w", wraplength=265,
             bg="white", fg=muted, font=(face, 10)).pack(side="left", fill="x", expand=True)
    tk.Frame(window, height=1, bg="#DCE5EB").pack(side="bottom", fill="x")
    side = tk.Frame(window, bg=paper, padx=10, pady=15)
    side.pack(side="left", fill="y")
    tk.Label(side, text="审阅目录", bg=paper, fg=muted, anchor="w",
             font=(face, 10, "bold")).pack(fill="x", padx=9, pady=(0, 10))
    nav = tk.Listbox(side, width=24, font=(face, 10), fg=ink, bg=paper, activestyle="none",
                     bd=0, highlightthickness=0, exportselection=False, selectborderwidth=0,
                     selectbackground="#CDECE5", selectforeground=teal)
    nav.pack(fill="both", expand=True)
    body = tk.Frame(window, bg="white")
    body.pack(fill="both", expand=True)
    bar = ttk.Scrollbar(body)
    bar.pack(side="right", fill="y")
    text = tk.Text(body, wrap="char", padx=24, pady=16, relief="flat", highlightthickness=0,
                   font=(face, 12), fg=ink, bg="white", spacing2=4, spacing3=8,
                   width=1, height=1, cursor="arrow", selectbackground="#B9DED9")
    text.pack(fill="both", expand=True)
    text.tag_configure("heading", font=(face, 13, "bold"), foreground=teal, background=light,
                       spacing1=10, spacing3=10, lmargin1=10, lmargin2=10, rmargin=8)
    text.tag_configure("label", font=(face, 10, "bold"), foreground=muted)
    text.tag_configure("warn", font=(face, 10, "bold"), foreground="#A54512")
    text.tag_configure("meta", font=(face, 10), foreground=muted)
    text.tag_configure("gap", font=(face, 5), spacing3=1)
    anchors = []
    for header, rows in sections_data:
        nav.insert("end", "  " + header.replace("\n", " "))
        anchors.append(text.index("end-1c"))
        text.insert("end", header + "\n", "heading")
        text.insert("end", "\n", "gap")
        for label, value in rows:
            text.insert("end", label + "    ", "warn" if label in ("风险", "阻塞", "解除指定", "限制") else "label")
            text.insert("end", value + "\n", "meta" if label.endswith("指纹") else "body")
        text.insert("end", "\n", "meta")

    def navigate(event):
        if nav.curselection():
            text.yview(anchors[nav.curselection()[0]])

    def scroll(first, last):
        bar.set(first, last)
        top_line = text.index("@0,0")
        idx = max(i for i, anchor in enumerate(anchors) if text.compare(anchor, "<=", top_line))
        if float(last) >= 1 and nav.curselection() and nav.curselection()[0] > idx:
            return
        if not nav.selection_includes(idx):
            nav.selection_clear(0, "end")
            nav.selection_set(idx)
            nav.see(idx)

    nav.bind("<<ListboxSelect>>", navigate)
    nav.selection_set(0)
    bar.configure(command=text.yview)
    text.configure(state="disabled", yscrollcommand=scroll)
    window.protocol("WM_DELETE_WINDOW", window.quit)
    window.bind("<Escape>", lambda event: window.quit())
    window.after_idle(window.lift)
    text.focus_set()
    return answer


def decision(title, content, dialog, *, project, data, impact=None):
    """Keep the caller attached until a person reviews this revision."""
    if dialog:
        try:
            import tkinter as tk
        except ImportError as exc:
            raise ValueError("Tk unavailable. Use a local interactive terminal") from exc
        try:
            window = tk.Tk()
            try:
                accepted = review_window(window, title, project, sections(data, impact))
                window.mainloop()
                ok = accepted.get()
            finally:
                window.destroy()
        except (RuntimeError, OSError, tk.TclError) as exc:
            raise ValueError(f"Cannot open review window. Use a local interactive terminal: {exc}") from exc
    else:
        if not (sys.stdin.isatty() and sys.stderr.isatty()):
            raise ValueError("Interactive review required. Use --dialog or a local terminal")
        print(project, content, sep="\n", file=sys.stderr)
        print(title + " [y/N] ", file=sys.stderr, end="", flush=True)
        ok = sys.stdin.readline().strip().lower() == "y"
    if not ok:
        raise ValueError("Review declined. No approval was recorded")
    return {"action": title, "time": datetime.now(timezone.utc).isoformat(),
            "method": "dialog" if dialog else "terminal"}


def blockers(project):
    """One entry per issue, retaining each origin and the stage it blocks."""
    current, state = project.current, project.state
    entries = {}

    def add(text, origin, stage):
        key = text.strip()
        row = entries.setdefault(key, {"issue": key, "origins": [], "blocks": stage})
        if origin not in row["origins"]:
            row["origins"].append(origin)

    if "proposal" in current:
        for question in project.read("proposal")["open_questions"]:
            add(question, "需求草稿", "需求确认")
    if "candidate" in current:
        for issue in project.read("candidate").get("issues", []):
            add(issue, "候选校验", "设计 BOM")
    if project.wired():
        pending = project.erc_pending()
        if pending == "erc":
            add("运行 erc.py 检查已登记的布线工程", "原理图 ERC", "原理图检查")
        elif pending == "review_erc":
            add("核对 ERC 规则、网表差异和引脚冲突", "原理图 ERC", "原理图检查")
        elif "erc" in current and project.read("erc")["status"] == "review_nc":
            flow = project.read("plan")["board_flow"] or {}
            if flow.get("schematic_check") not in project.completed():
                pins = ", ".join(p["ref"] + "." + p["pin"] for p in project.read("erc")["matched_nc"])
                add("逐脚复核悬空警告及 NC 标记 " + pins, "原理图 ERC", "原理图检查")
    gaps, checks = project.source_policy()
    for gap in gaps:
        add(gap, "资料索引", "设计 BOM")
    for check in checks:
        add(check["issue"], "资料索引", "生产 BOM")
        add(check["issue"], check["task_id"] + " 样机待验证", "生产 BOM")
        entries[check["issue"].strip()]["verification"] = check["verification"]
    for issue in state["pending"]:
        add(issue, "候选待决", "设计 BOM")
    if "sources" in current:
        labels = {"spec": "规格", "reference": "参考", "measurement": "实测"}
        for row in project.read("sources")["records"]:
            prefix = row["part"] + " / " + row["field"] + " "
            for key, entry in entries.items():
                if "资料索引" in entry["origins"] and key.startswith(prefix):
                    kind = labels.get(row.get("kind"), "出处")
                    value = row["value"] if row["value"] is not None else "未定位"
                    citation = f"{kind} · {row['file']} · {row['version']} · {row['page']} · {value}"
                    if citation not in entry.setdefault("evidence", []):
                        entry["evidence"].append(citation)
    return sorted(entries.values(), key=lambda item: item["blocks"] == "生产 BOM")


def progress(project):
    state, current = project.state, project.current
    lines = ["# 项目进度", "", f"版本 r{state['revision']:04d} · 下一步 {state['next']}", ""]
    if "erc" in current:
        erc = project.read("erc")
        counts = erc["rule_counts"]
        label = {"passed": "严格通过", "failed": "未通过", "review_nc": "悬空警告待人工复核"}[erc["status"]]
        if erc["status"] == "review_nc":
            flow = project.read("plan")["board_flow"] or {}
            if flow.get("schematic_check") in project.completed():
                label = "已登记 NC 人工复核，严格检查仍有警告"
        lines += [f"原理图 ERC · {label} · 错误组 {counts['fatalError'] + counts['error']} · "
                  f"警告组 {counts['warn']} · 网表差异 {len(erc['comparison']['differences'])} · "
                  f"引脚问题 {len(erc['electrical_issues'])} · `{current['erc']['path']}`", ""]
    issues = blockers(project)
    if issues:
        lines += ["## 阻塞事项与样机验证", ""]
        for item in issues:
            lines.append(f"- **阻塞{item['blocks']}** · {cell(item['issue'])} （{'、'.join(item['origins'])}）")
            if "verification" in item:
                lines.append("  - 验证方法　" + cell(item["verification"]))
            lines.extend("  - " + cell(v) for v in item.get("evidence", []))
    lines += ["", "## 当前记录", ""]
    for key, entry in current.items():
        lines.append(f"- {key} · r{entry['revision']:04d} · {cell(entry['path'])}")
        if key in ("candidate", "bom"):
            data = project.read(key)
            if not data["ok"]:
                lines.append("  - 校验未通过，详见阻塞事项。")
            else:
                lines.append(f"  - {data.get('grade', '旧版')} · {data['line_count']} 行 · "
                             f"单板 {sum(r['per_board'] for r in data['items'])} 件 · "
                             f"报价 {data['priced_lines']}/{data['line_count']} 行")
                lines.extend("  - " + cell(v) for v in data["warnings"])
    if state["next"] == "review_legacy":
        lines.append("旧版记录缺少交互审阅凭据，重新提交需求和计划后才能执行。")
    elif "plan" in current:
        lines += ["", "## 已批准计划的执行情况", ""]
        done = project.completed()
        for task in project.read("plan")["tasks"]:
            missing = sorted(set(task["depends_on"]) - done)
            status = "已有记录" if task["id"] in done else "未完成"
            if missing or task["blockers"]:
                status = "受阻 " + cell(missing + task["blockers"])
            lines.append(f"- {task['id']} · {cell(task['title'])} · {status}")
    lines += ["", "## 失效记录", ""]
    lines += [f"- 失效 {item['stage']} · r{item['revision']:04d}" for item in state["stale"]]
    lines += ["", "文件登记不能证明实物验收或交付签字。"]
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, epilog="Exit 0 rendered, 2 input error.")
    parser.add_argument("input", type=Path, help="Brief, plan or pin assignment JSON")
    args = parser.parse_args()
    try:
        sys.stdout.buffer.write(render(read_json(args.input.read_bytes(), args.input)).encode("utf-8"))
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError) as exc:
        parser.error(str(exc))
