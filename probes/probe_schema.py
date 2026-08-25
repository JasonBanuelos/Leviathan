import sys
import os
import time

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
print(f"Schema size: {len(str(schema))} characters")

try:
    print("Calling API with schema...")
    start = time.time()
    response = client.chat.completions.create(
        model=model,
        messages=[{"role": "user", "content": "test"}],
        response_format={
            "type": "json_schema",
            "json_schema": {
                "name": "BrainstormerAction",
                "schema": schema,
                "strict": True,
            }
        },
        stream=True,
    )
    for chunk in response:
        pass
    elapsed = time.time() - start
    print(f"Success! Time: {elapsed:.2f}s")
except Exception as e:
    elapsed = time.time() - start
    print(f"Failed! Time: {elapsed:.2f}s. Exception: {e}")
