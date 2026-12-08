import json, os, pathlib, subprocess, time, statistics, random, math
root = pathlib.Path(__file__).resolve().parent
plugin = pathlib.Path(os.environ.get("CLAUDE_PLUGIN_ROOT", root)).resolve()
(root/"home").mkdir(exist_ok=True)
groups = json.loads((plugin / "hooks/hooks.json").read_text())["hooks"]["PreToolUse"]
env = {**os.environ, "HOME":str(root/"home"), "CLAUDE_PLUGIN_ROOT":str(plugin), "PROBE":str(root/"target/release/linear-probe")}
items = []
for label, i, tool, args in [
    ("Bash pwd",0,"Bash",{"command":"pwd"}),
    ("Linear comment",2,"mcp__claude_ai_Linear__save_comment",{"body":"Build tests passed."}),
    ("Linear diff",2,"mcp__claude_ai_Linear__merge_diff",{})]:
    body = json.dumps({"tool_name":tool,"tool_input":args}).encode()
    cmd = groups[i]["hooks"][0]["command"]
    items.append((label,cmd,body))
    if (root/"target/release/linear-probe").exists() and i == 2:
        items.append((label+" Rust", 'f="$PROBE"; "$f"',body))
def run(item):
    label, cmd, body=item
    t=time.perf_counter_ns()
    p=subprocess.run(["/bin/sh","-c",cmd],input=body,env=env,cwd=root,capture_output=True,check=True)
    elapsed=(time.perf_counter_ns()-t)/1e6
    assert not p.stderr and (json.loads(p.stdout)["hookSpecificOutput"]["permissionDecision"]=="deny" if label.startswith("Linear diff") else not p.stdout)
    return elapsed
results={i[0]:[] for i in items}
for item in items: run(item)
rng=random.Random(432)
for _ in range(60):
    rng.shuffle(items)
    for item in items: results[item[0]].append(run(item))
for name, times in results.items():
    print(name, "median %.2f ms, p95 %.2f ms"%(statistics.median(times),sorted(times)[math.ceil(.95*len(times))-1]))
