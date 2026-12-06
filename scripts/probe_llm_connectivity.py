import argparse
import json
import sys



def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", default="boyue/deepseek-v4-pro-0813")
    args, remaining = parser.parse_known_args()
    sys.argv = [sys.argv[0], "--brain-model", args.model, "--sa-model", args.model, *remaining]
    import config
    from utils.llm_factory import get_brain_client_langchain

    try:
        response = get_brain_client_langchain().invoke("Reply with exactly: OK")
        content = response.content
        if isinstance(content, list):
            content = "".join(
                str(block.get("text", "")) if isinstance(block, dict) else str(block)
                for block in content
            )
        print(json.dumps({
            "status": "ok" if str(content).strip() else "empty_response",
            "model": config.BRAIN_MODEL_NAME,
            "response": str(content).strip()[:100],
        }, ensure_ascii=False))
        return 0 if str(content).strip() else 2
    except Exception as exc:
        print(json.dumps({
            "status": "error",
            "model": config.BRAIN_MODEL_NAME,
            "error_type": type(exc).__name__,
            "error": str(exc)[:1000],
        }, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
