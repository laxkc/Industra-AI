from app.config import ANTHROPIC_API_KEY
from app.config import ANTHROPIC_MODEL
import anthropic

c = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)

try:
    r = c.messages.create(
        model=ANTHROPIC_MODEL,
        max_tokens=32,
        messages=[
            {
                "role": "user",
                "content": "reply with OK"
            }
        ],
    )
    print("OK:", r.content[0].text)

except anthropic.APIError as e:
    print("APIError:", type(e).__name__, "-", e)