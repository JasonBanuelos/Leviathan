import sys
import os
import time

from openai import OpenAI

client = OpenAI(
    api_key=os.environ.get("MINI_VT_API_KEY", "dummy"),
    base_url=os.environ.get("MINI_VT_BASE_URL", "https://llm-api.arc.vt.edu/api/v1")
)
model = os.environ.get("MINI_VT_MODEL", "GLM-5.3")  # Kimi-K3 retired 2026-09

messages = [
    {"role": "user", "content": "return a json object with key 'test' and value 'yes'"}
]

print(f"Calling API in json_object mode...")
try:
    start = time.time()
    response = client.chat.completions.create(
        model=model,
        messages=messages,
        # no format,
        stream=False,
    )
    for chunk in response:
        pass
    elapsed = time.time() - start
    print(f"Success! Time: {elapsed:.2f}s")
except Exception as e:
    elapsed = time.time() - start
    print(f"Failed! Time: {elapsed:.2f}s. Exception: {e}")
