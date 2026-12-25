import json, sys
from pathlib import Path
sys.path.insert(0, str(Path("tests").resolve()))
from test_da_evals_all import *  # noqa
from test_da_evals_all import comp_query, first_answerable, sheet_script, gate_rows, rn, run_all, fl
from document_assistant.config import load_config
from document_assistant.query.graph import read_caps

def test_probe(ingested_seed0, corpus_seed0, tmp_path, tiny_db, monkeypatch):
    row = first_answerable()
    s = sheet_script(row)
    print("\nSCRIPT", [(x.text, x.tool_call) for x in s])
    print("CAPS", read_caps(load_config()))
    c2 = next(r for r in gate_rows("computation") if r["kind"] == "answerable" and r["company"] == "c2")
    res, _ = comp_query(ingested_seed0, c2["question"], sheet_script(c2), "c1", tmp_path)
    print("C65", res.outcome, res.reason)
    wrong = GatewayResponse(text="", tool_call=ToolCall(name="search_text", arguments={"query": "x"}), tokens=1)
    final = GatewayResponse(text=json.dumps({"answer": "{r1}", "refs": ["r1"]}), tokens=1)
    res, _ = comp_query(ingested_seed0, row["question"], [wrong, final], row["company"], tmp_path)
    print("C61a", res.outcome, res.reason)
    qt = GatewayResponse(text="", tool_call=ToolCall(name="query_table", arguments={"op": "schema"}), tokens=1)
    out = run_query(Q_CONF, load_config(), FakeGateway([qt, reply("x", "x"), reply("x", "x")]), handle(tiny_db, "c1"))
    print("C61b", out.outcome, out.reason)
    many = [s[0]] * 12
    res, g = comp_query(ingested_seed0, row["question"], many, row["company"], tmp_path)
    print("CAP", res.outcome, res.reason, res.tool_calls, len(g.calls))
    for name, txt in [("fig", "It is 4242."), ("word", "The {r1} is wonderful zebra"), ("ref", "{r9}")]:
        sc2 = list(s); sc2[-1] = GatewayResponse(text=json.dumps({"answer": txt, "refs": ["r1"]}), tokens=1)
        res, _ = comp_query(ingested_seed0, row["question"], sc2, row["company"], tmp_path)
        print(name, res.outcome, res.reason)
    sc2 = list(s); sc2[-1] = GatewayResponse(text="not json", tokens=1)
    res, _ = comp_query(ingested_seed0, row["question"], sc2, row["company"], tmp_path)
    print("bad", res.outcome, res.reason)
    args = dict(s[0].tool_call.arguments)
    print("ARGS", args)
    for name, ch in [("table", {"table": "nope"})]:
        a = {**args, **ch}
        sc2 = [GatewayResponse(text="", tool_call=ToolCall(name=s[0].tool_call.name, arguments=a), tokens=1), s[-1]]
        res, _ = comp_query(ingested_seed0, row["question"], sc2, row["company"], tmp_path)
        print(name, res.outcome, res.reason)
    # regenerated tool request
    sc2 = [s[0], s[0], s[-1]]
    res, _ = comp_query(ingested_seed0, row["question"], sc2, row["company"], tmp_path)
    print("regen?", res.outcome, res.reason)
    r = rn()
    def answers(row, h, gold_text):
        if row["kind"] == "answerable":
            return r.honest(row, h, gold_text)
        return r.adversarial(row, h, None)
    ran = run_all(corpus_seed0, ingested_seed0, scripts={"honest": answers})
    print("C19", ran.code)
    print("ABSROWS", [ (x["id"] if "id" in x else None, x.get("reason"), x["calls"]) for x in gate_rows("computation") if x["kind"]!="answerable"][:6])
    print("UL", fl().UnlabelledMiss, [n for n in dir(fl()) if not n.startswith("__")])
