import sys
import os
import time
import json

# Add the parent directory to the path so we can import agents
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agents import get_model_name, BrainstormerAction
from openai import OpenAI

client = OpenAI(
    api_key=os.environ.get("MINI_VT_API_KEY", "dummy"),
    base_url=os.environ.get("MINI_VT_BASE_URL", "https://llm-api.arc.vt.edu/api/v1")
)
model = get_model_name("brainstormer")

schema = BrainstormerAction.model_json_schema()
# Condense schema
def remove_descriptions(obj):
    if isinstance(obj, dict):
        return {k: remove_descriptions(v) for k, v in obj.items() if k not in ("description", "title")}
    elif isinstance(obj, list):
        return [remove_descriptions(v) for v in obj]
    return obj

schema_min = remove_descriptions(schema)
schema_str = json.dumps(schema_min)

messages = [
    {"role": "user", "content": "test"},
    {"role": "system", "content": f"\n\nYou MUST return raw JSON matching this schema:\n{schema_str}"}
]

print(f"Calling API in json_object mode... schema size: {len(schema_str)}")
try:
    start = time.time()
    response = client.chat.completions.create(
        model=model,
        messages=messages,
        response_format={"type": "json_object"},
        stream=True,
    )
    for chunk in response:
        pass
    elapsed = time.time() - start
    print(f"Success! Time: {elapsed:.2f}s")
except Exception as e:
    elapsed = time.time() - start
    print(f"Failed! Time: {elapsed:.2f}s. Exception: {e}")
