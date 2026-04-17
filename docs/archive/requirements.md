# Core Design of the system

## Problem
When there is machine, devices; normal user don't know how to use the manual and don't read whole dense technical content. Because it is complex which needs expert level. 

## Task
Building the multimodal reasoning agent using the claude agent sdk. The agent must be able to anser deep technical questions about the product accurately, helpfully, and not just in text. Need to build a full interactive expereience, intergrate voice. If agent is more ambitious and polished, it is better.

## Testing
**Deep Technical Accuracy**
Agent needs to anaswer questions like these correclty for examples:
* "What's the duty cycle for MIG welding at 200A on 240V?"
* "I'm getting porosity in my flux-cored welds. What should I check?"
* "What polarity setup do I need for TIG welding? Which socket does the ground clamp go in?"

Test with questions that require cross-referencing multiple manual sections, understanding visual content (diagrams, schematics, charts), and handling ambiguous questions that need clarification from the user

**Multimodal Responses**
Not only text
* If someone asks about polarity setup, the agent should draw or show a diagram of which cable goes in which socket, not just describe it.
* If the answer relates to a specific image in the manual (the wire feed mechanism, the front panel controls, the weld diagnosis examples), the agent should surface that image.
* If a question is complex enough, the agent should generate interactive content: a duty cycle calculator, a troubleshooting flowchart, a settings configurator that takes process + material + thickness and outputs recommended wire speed and voltage.

When something is too cognitively hard to explain in words, the agent should draw it. Real-time diagrams, interactive schematics, visual walkthroughs generated through code.

**Tone and Helpfulness**
Imagine your user just bought this welder and is standing in their garage trying to set it up. They are not an idiot, but they're not a professional welder either.

**Knowledge Extraction Quality**
The manual has a mix of text, tables, labeled diagrams, schematics, and decision matrices. Some critical information exists only in images (the welding process selection chart, the weld diagnosis photos, the wiring schematics). We want to see that your agent understands and presents the visual content, not just the text.


## Tech Requirements
* Use the Anthropic Claude Agent SDK as the foundation for your agent.
* The project must run locally with a single API key provided via .env.


