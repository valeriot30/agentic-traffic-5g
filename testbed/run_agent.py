"""Run the agent, then save and print its answer after capture stops."""

result = None
error = None
try:
    images = globals().get("images", [])
    result = agent.run(prompt, images=images) if images else agent.run(prompt)
except Exception as exc:
    error = str(exc)
    raise
finally:
    finish_capture()
    save_result(result, error)

print("\nFINAL RESULT:")
print(result)
