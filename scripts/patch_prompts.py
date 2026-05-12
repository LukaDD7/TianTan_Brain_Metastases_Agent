import os
import glob
import re

prompt_dir = "/Users/lucachangretta/Agent_Workspace/TiantanBM_Agent/agents"
prompt_files = glob.glob(os.path.join(prompt_dir, "*_prompt.py"))

new_text = """### 终止协议 (CRITICAL TERMINATION RULE) - 强制防死循环
当你完成了所有证据收集并得出了最终结论后，**必须且只能调用提供的 Schema 工具（例如与你角色对应的 Output 工具）** 来提交最终结果。
**警告：**
1. **绝对不要**通过 `execute` 工具（如 `echo` 或 `python print`）打印 JSON。
2. **绝对不要**在纯文本回复中直接输出 JSON。
3. 你的唯一合法退出路径是调用那个与你输出结构对应的专属工具。"""

for file_path in prompt_files:
    with open(file_path, "r", encoding="utf-8") as f:
        content = f.read()
    
    # We will use regex to be safe about slight whitespace variations.
    pattern = re.compile(r"### 终止协议 \(CRITICAL TERMINATION RULE\) - 强制防死循环.*?(系统将崩溃！\*\*|直接以 \{ 开头，以 \} 结尾！)\s*\"\"\"", re.DOTALL)
    
    if pattern.search(content):
        updated_content = pattern.sub(new_text + '\n"""', content)
        with open(file_path, "w", encoding="utf-8") as f:
            f.write(updated_content)
        print(f"Updated {os.path.basename(file_path)}")
    else:
        print(f"Could not find matching pattern in {os.path.basename(file_path)}")
