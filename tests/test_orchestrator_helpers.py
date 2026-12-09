from brain.agent.orchestrator import Orchestrator


def test_attach_images_converts_last_user_message():
    msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": "hi"}]
    Orchestrator._attach_images(msgs, ["data:image/png;base64,AAA"])
    parts = msgs[1]["content"]
    assert parts[0] == {"type": "text", "text": "hi"}
    assert parts[1]["image_url"]["url"].startswith("data:image/png")
