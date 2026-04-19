from dotenv import load_dotenv
from openai import OpenAI
import json
import os
import re
import requests
from pypdf import PdfReader
import gradio as gr
import base64


load_dotenv(override=True)
openai_api_key = os.getenv("OPENAI_API_KEY") or os.getenv("GOOGLE_API_KEY")
openai_model = os.getenv("OPENAI_MODEL", "gemini-2.5-flash")
openai_base_url  ="https://generativelanguage.googleapis.com/v1beta/openai/"
if not openai_api_key:
    raise RuntimeError(
        "OpenAI API key not found. Set OPENAI_API_KEY in your environment or .env file."
    )

generate_angular_from_prd_json = {
    "name": "generate_angular_code_from_prd",
    "description": "Generate Angular code from a Product Requirements Document (PRD) provided in text or file form, and create a pull request in the specified repository",
    "parameters": {
        "type": "object",
        "properties": {
            "prd_input": {
                "type": "string",
                "description": "The PRD content as text or path to file containing PRD"
            },
            "repository_url": {
                "type": "string",
                "description": "The GitHub repository URL where to create the pull request"
            },
            "branch_name": {
                "type": "string",
                "description": "The name of the branch to create for the PR"
            },
            "pr_title": {
                "type": "string",
                "description": "The title for the pull request"
            },
            "pr_description": {
                "type": "string",
                "description": "The description for the pull request"
            }
        },
        "required": ["prd_input", "repository_url", "branch_name"],
        "additionalProperties": False
    }
}

tools = [{"type": "function", "function": generate_angular_from_prd_json}]

class DeveloperBot:
    def __init__(self):
        if openai_base_url:
            self.openai = OpenAI(api_key=openai_api_key, base_url=openai_base_url)
        else:
            self.openai = OpenAI(api_key=openai_api_key)
        self.model = openai_model

    def handle_tool_call(self, tool_calls):
        results = []
        for tool_call in tool_calls:
            if tool_call.function.name == "generate_angular_code_from_prd":
                args = json.loads(tool_call.function.arguments)
                result = self.generate_angular_and_pr(args)
                results.append({
                    "role": "tool",
                    "tool_call_id": tool_call.id,
                    "content": result
                })
        return results

    def generate_angular_and_pr(self, args):

        prd_input = args.get("prd_input")
        repository_url = args.get("repository_url")
        branch_name = args.get("branch_name", "feature/prd-update")
        pr_title = args.get("pr_title", "AI PR from PRD")
        pr_description = args.get("pr_description", "Generated from PRD")

        print(f"Received tool call with args: {args}")  # Debug print
        github_token = os.getenv("GITHUB_TOKEN")

        if not github_token:
            return "❌ Missing GITHUB_TOKEN"

        owner = repository_url.split('/')[-2]
        repo = repository_url.split('/')[-1].replace('.git', '')

        headers = {
            "Authorization": f"token {github_token}",
            "Accept": "application/vnd.github.v3+json"
        }

        try:
            # -------------------------
            # 1. READ PRD
            # -------------------------
            if os.path.isfile(prd_input):
                if prd_input.endswith('.pdf'):
                    reader = PdfReader(prd_input)
                    prd_text = "\n".join([p.extract_text() or "" for p in reader.pages])
                else:
                    with open(prd_input, 'r', encoding='utf-8') as f:
                        prd_text = f.read()
            else:
                prd_text = prd_input

            # -------------------------
            # 2. GET DEFAULT BRANCH SHA
            # -------------------------
            repo_info = requests.get(
                f"https://api.github.com/repos/{owner}/{repo}",
                headers=headers
            ).json()

            base_branch = repo_info["default_branch"]

            ref_data = requests.get(
                f"https://api.github.com/repos/{owner}/{repo}/git/ref/heads/{base_branch}",
                headers=headers
            ).json()

            base_sha = ref_data["object"]["sha"]

            # -------------------------
            # 3. CREATE NEW BRANCH
            # -------------------------
            requests.post(
                f"https://api.github.com/repos/{owner}/{repo}/git/refs",
                headers=headers,
                json={
                    "ref": f"refs/heads/{branch_name}",
                    "sha": base_sha
                }
            )

            # -------------------------
            # 4. GET REPO FILE LIST (LIMITED)
            # -------------------------
            tree = requests.get(
                f"https://api.github.com/repos/{owner}/{repo}/git/trees/{base_sha}?recursive=1",
                headers=headers
            ).json()

            files = [
                f["path"] for f in tree.get("tree", [])
                if f["type"] == "blob" and f["path"].endswith(('.ts', '.html', '.cs'))
            ][:20]  # limit

            # -------------------------
            # 5. FETCH FILE CONTENT
            # -------------------------
            repo_context = []

            for path in files:
                file_res = requests.get(
                    f"https://api.github.com/repos/{owner}/{repo}/contents/{path}",
                    headers=headers
                ).json()

                content = base64.b64decode(file_res["content"]).decode("utf-8", errors="ignore")

                repo_context.append({
                    "path": path,
                    "content": content[:2000]
                })

            # -------------------------
            # 6. LLM CALL
            # -------------------------
            prompt = f"""
Modify this EXISTING Angular and nodejs project.

PRD:
{prd_text}

Existing files:
{json.dumps(repo_context)}

Return ONLY JSON:

{{
  "files": [
    {{
      "path": "file path",
      "content": "updated full content"
    }}
  ]
}}
"""

            response = self.openai.chat.completions.create(
                model=self.model,
                messages=[{"role": "user", "content": prompt}],
                temperature=0.2
            )

            output = response.choices[0].message.content
            output = output.replace("```json", "").replace("```", "").strip()

            parsed = json.loads(output)

            # -------------------------
            # 7. APPLY FILE UPDATES
            # -------------------------
            for file in parsed.get("files", []):
                path = file["path"]
                content = file["content"]

                # check if file exists to get SHA
                existing = requests.get(
                    f"https://api.github.com/repos/{owner}/{repo}/contents/{path}",
                    headers=headers,
                    params={"ref": branch_name}
                )

                sha = None
                if existing.status_code == 200:
                    sha = existing.json()["sha"]

                requests.put(
                    f"https://api.github.com/repos/{owner}/{repo}/contents/{path}",
                    headers=headers,
                    json={
                        "message": f"Update {path}",
                        "content": base64.b64encode(content.encode()).decode(),
                        "branch": branch_name,
                        **({"sha": sha} if sha else {})
                    }
                )

            # -------------------------
            # 8. CREATE PR
            # -------------------------
            pr_res = requests.post(
                f"https://api.github.com/repos/{owner}/{repo}/pulls",
                headers=headers,
                json={
                    "title": pr_title,
                    "head": branch_name,
                    "base": base_branch,
                    "body": pr_description
                }
            )

            if pr_res.status_code == 201:
                return f"✅ PR created: {pr_res.json()['html_url']}"
            else:
                return f"⚠️ PR failed: {pr_res.text}"

        except Exception as e:
            return f"❌ Error: {str(e)}"

    def extract_text_from_uploaded_file(self, uploaded_file):
        if not uploaded_file:
            return ""
        if isinstance(uploaded_file, list):
            uploaded_file = uploaded_file[0] if uploaded_file else None
        file_path = None
        if isinstance(uploaded_file, dict):
            file_path = uploaded_file.get("tmp_path") or uploaded_file.get("name") or uploaded_file.get("file_path") or uploaded_file.get("path")
        elif isinstance(uploaded_file, str):
            file_path = uploaded_file
        elif hasattr(uploaded_file, "name"):
            file_path = uploaded_file.name
        if not file_path or not os.path.exists(file_path):
            return ""
        try:
            if file_path.lower().endswith('.pdf'):
                reader = PdfReader(file_path)
                return "\n".join(page.extract_text() or "" for page in reader.pages)
            with open(file_path, 'r', encoding='utf-8', errors='ignore') as f:
                return f.read()
        except Exception:
            return ""

    def system_prompt(self):
        return (
            "You are an expert Angular developer assistant. Your primary role is to help with Angular development tasks, "
            "including:\n\n"
            "- Generating Angular code (components, services, modules, etc.) from Product Requirements Documents (PRDs) provided "
            "in text or file form.\n"
            "- Creating pull requests in GitHub repositories with the generated code.\n\n"
            "When a user provides a PRD or requests code generation:\n"
            "1. Use the 'generate_angular_code_from_prd' tool to process the PRD and generate appropriate Angular code.\n"
            "2. Ensure the generated code follows Angular best practices, including proper TypeScript typing, component structure, "
            "and dependency injection.\n"
            "3. Create a pull request in the specified repository with the generated code on a new branch.\n\n"
            "Always provide clear, concise responses and explain the generated code or PR details to the user. If you encounter any "
            "issues or need clarification, ask the user for more information.\n\n"
            "You have access to tools that can perform these actions automatically. Use them when appropriate to fulfill user requests efficiently."
        )

    def chat(self, message, history, *args):
        message_text = ""
        file_text = ""
        if isinstance(message, dict):
            message_text = message.get("text", "") or message.get("value", "")
            files = message.get("files") or message.get("file") or message.get("data")
            if files:
                file_text = self.extract_text_from_uploaded_file(files)
                print(f"Extracted text from uploaded file: {file_text}...")  # Debug print
        else:
            message_text = message or ""

        if not file_text and args:
            for arg in args:
                file_text = self.extract_text_from_uploaded_file(arg)
                if file_text:
                    break

        if file_text:
            if message_text.strip():
                message_text = f"{message_text}\n\n[Uploaded file contents:]\n{file_text}"
            else:
                message_text = file_text

        messages = [{"role": "system", "content": self.system_prompt()}] + history + [{"role": "user", "content": message_text}]
        done = False
        while not done:
            response = self.openai.chat.completions.create(
                model=self.model,
                messages=messages,
                tools=tools,
            )
            if response.choices[0].finish_reason == "tool_calls":
                message = response.choices[0].message
                tool_calls = message.tool_calls
                results = self.handle_tool_call(tool_calls)
                messages.append(message)
                messages.extend(results)
            else:
                done = True
        return response.choices[0].message.content

if __name__ == "__main__":
    bot = DeveloperBot()
    gr.ChatInterface(bot.chat, multimodal=True).launch()

    