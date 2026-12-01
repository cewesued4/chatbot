"""
Notebook-style interface in Streamlit, with LLM access from inside cells.

Run:
    pip install streamlit openai anthropic pandas matplotlib nbformat
    export OPENAI_API_KEY=sk-...   # or ANTHROPIC_API_KEY
    streamlit run notebook_app.py
"""
import ast
import base64
import contextlib
import io
import os
import sys
import traceback
import uuid

os.environ.setdefault("MPLBACKEND", "Agg")  # headless matplotlib

import streamlit as st
import matplotlib.pyplot as plt
PROVIDERS = {
    "OpenAI": {"env": "OPENAI_API_KEY", "model": "gpt-4o"},  # swap for your model
    "Anthropic": {"env": "ANTHROPIC_API_KEY", "model": "claude-sonnet-5-5"},
}

st.set_page_config(page_title="LLM Notebook", layout="wide")


# --------------------------------------------------------------------------
# LLM helpers (also exposed to cells as ask())
# --------------------------------------------------------------------------
def _api_key(provider):
    key = os.getenv(PROVIDERS[provider]["env"]) or st.session_state.get("api_key")
    if not key:
        raise RuntimeError(
            f"No API key. Set {PROVIDERS[provider]['env']} or enter it in the sidebar."
        )
    return key


def ask(prompt, system="You are a helpful assistant.", max_tokens=1024, history=None):
    """Call the selected LLM. Usable inside any cell: `ask("Summarize df.describe()")`."""
    provider = st.session_state.get("provider", "OpenAI")
    model = st.session_state.get("model") or PROVIDERS[provider]["model"]
    key = _api_key(provider)
    history = list(history or [])

    if provider == "OpenAI":
        from openai import OpenAI

        messages = [{"role": "system", "content": system}] + history
        messages.append({"role": "user", "content": prompt})
        resp = OpenAI(api_key=key).chat.completions.create(
            model=model, messages=messages, max_completion_tokens=max_tokens
        )
        return resp.choices[0].message.content or ""

    import anthropic

    messages = history + [{"role": "user", "content": prompt}]
    resp = anthropic.Anthropic(api_key=key).messages.create(
        model=model, max_tokens=max_tokens, system=system, messages=messages
    )
    return "".join(b.text for b in resp.content if b.type == "text")


# --------------------------------------------------------------------------
# "Kernel": one persistent namespace per browser session
# --------------------------------------------------------------------------
def fresh_namespace():
    return {"__name__": "__main__", "ask": ask}


def run_code(src, ns):
    """Execute src in ns like Jupyter: capture stdout, last expression, figures."""
    outputs = []
    buf = io.StringIO()
    try:
        tree = ast.parse(src)
        last = None
        if tree.body and isinstance(tree.body[-1], ast.Expr):
            last = ast.Expression(tree.body.pop().value)
            ast.fix_missing_locations(last)
        value = None
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            exec(compile(tree, "<cell>", "exec"), ns)
            if last is not None:
                value = eval(compile(last, "<cell>", "eval"), ns)
        if buf.getvalue():
            outputs.append(("text", buf.getvalue()))
        if value is not None:
            outputs.append(("value", value))
        if "matplotlib.pyplot" in sys.modules:
            plt = sys.modules["matplotlib.pyplot"]
            for num in plt.get_fignums():
                img = io.BytesIO()
                plt.figure(num).savefig(img, format="png", bbox_inches="tight")
                outputs.append(("image", img.getvalue()))
            plt.close("all")
    except Exception:
        if buf.getvalue():
            outputs.append(("text", buf.getvalue()))
        outputs.append(("error", traceback.format_exc()))
    return outputs


# --------------------------------------------------------------------------
# State
# --------------------------------------------------------------------------
if "ns" not in st.session_state:
    st.session_state.ns = fresh_namespace()
    st.session_state.cells = []
    st.session_state.counter = 0


def add_cell(kind="code", source="", index=None):
    cell = {"id": uuid.uuid4().hex[:8], "type": kind, "outputs": [], "n": None}
    st.session_state[f"src_{cell['id']}"] = source
    cells = st.session_state.cells
    cells.insert(len(cells) if index is None else index, cell)


def get_src(cell):
    return st.session_state.get(f"src_{cell['id']}", "")


def run_cell(cell):
    if cell["type"] != "code":
        return
    st.session_state.counter += 1
    cell["n"] = st.session_state.counter
    cell["outputs"] = run_code(get_src(cell), st.session_state.ns)


def run_all():
    for c in st.session_state.cells:
        run_cell(c)


def delete_cell(i):
    st.session_state.cells.pop(i)


def move_cell(i, delta):
    cells = st.session_state.cells
    j = i + delta
    if 0 <= j < len(cells):
        cells[i], cells[j] = cells[j], cells[i]


def reset_kernel():
    st.session_state.ns = fresh_namespace()
    st.session_state.counter = 0
    for c in st.session_state.cells:
        c["outputs"], c["n"] = [], None


def notebook_context(max_chars=6000):
    """Serialize the notebook so the LLM can see what exists so far."""
    parts = []
    for c in st.session_state.cells:
        parts.append(f"[{c['type']}]\n{get_src(c)}")
        for kind, data in c["outputs"]:
            if kind in ("text", "error"):
                parts.append(f"[output]\n{data[:800]}")
            elif kind == "value":
                parts.append(f"[output]\n{repr(data)[:800]}")
    return "\n\n".join(parts)[-max_chars:]


def generate_cell():
    request = st.session_state.get("gen_request", "").strip()
    if not request:
        return
    system = (
        "You write Python code for one cell of a Jupyter-style notebook. "
        "Variables from earlier cells are already in scope. "
        "A helper `ask(prompt)` calls an LLM and returns a string. "
        "Return ONLY code, no markdown fences, no explanation."
    )
    prompt = f"Notebook so far:\n{notebook_context()}\n\nWrite a new cell that does: {request}"
    try:
        code = ask(prompt, system=system, max_tokens=1500).strip()
        if code.startswith("```"):
            code = code.split("\n", 1)[1].rsplit("```", 1)[0]
        add_cell("code", code)
        st.session_state.gen_error = None
    except Exception as e:
        st.session_state.gen_error = str(e)


def to_ipynb():
    import nbformat
    from nbformat.v4 import new_code_cell, new_markdown_cell, new_notebook

    nb = new_notebook(cells=[
        (new_code_cell if c["type"] == "code" else new_markdown_cell)(get_src(c))
        for c in st.session_state.cells
    ])
    return nbformat.writes(nb)


# --------------------------------------------------------------------------
# Sidebar
# --------------------------------------------------------------------------
with st.sidebar:
    st.header("Notebook")
    provider = st.selectbox("Provider", list(PROVIDERS), key="provider")
    st.text_input("Model", value=PROVIDERS[provider]["model"], key="model")
    if not os.getenv(PROVIDERS[provider]["env"]):
        st.text_input(f"{provider} API key", type="password", key="api_key")

    st.subheader("AI cell assistant")
    st.text_area("Describe the cell you want", key="gen_request", height=100)
    st.button("Generate cell", on_click=generate_cell, use_container_width=True)
    if st.session_state.get("gen_error"):
        st.error(st.session_state.gen_error)

    st.divider()
    st.button("Run all", on_click=run_all, use_container_width=True)
    st.button("Restart kernel", on_click=reset_kernel, use_container_width=True)
    try:
        st.download_button(
            "Download .ipynb", to_ipynb(), "notebook.ipynb", use_container_width=True
        )
    except ImportError:
        st.caption("pip install nbformat to enable .ipynb export")


# --------------------------------------------------------------------------
# Main: render cells
# --------------------------------------------------------------------------
def render_output(kind, data):
    if kind == "text":
        st.code(data, language=None)
    elif kind == "error":
        st.code(data, language="pytb")
    elif kind == "image":
        st.image(data)
    elif kind == "value":
        try:
            import pandas as pd
            if isinstance(data, (pd.DataFrame, pd.Series)):
                st.dataframe(data)
                return
        except ImportError:
            pass
        if isinstance(data, str):
            st.markdown(data)  # LLM replies render as markdown
        else:
            st.code(repr(data), language="python")


st.title("LLM Notebook")

if not st.session_state.cells:
    add_cell(
        "code",
        'reply = ask("Write a haiku about notebooks.")\nprint(reply)',
    )

for i, cell in enumerate(st.session_state.cells):
    cid = cell["id"]
    with st.container(border=True):
        label = f"In [{cell['n']}]" if cell["n"] else "In [ ]"
        left, mid = st.columns([1, 11])
        left.caption(label if cell["type"] == "code" else "Markdown")

        st.text_area(
            "cell", key=f"src_{cid}", label_visibility="collapsed",
            height=max(100, 24 * (get_src(cell).count("\n") + 2)),
        )

        b = st.columns([1, 1, 1, 1, 1, 6])
        b[0].button("Run", key=f"run_{cid}", on_click=run_cell, args=(cell,))
        b[1].button("↑", key=f"up_{cid}", on_click=move_cell, args=(i, -1))
        b[2].button("↓", key=f"dn_{cid}", on_click=move_cell, args=(i, 1))
        b[3].button("Del", key=f"del_{cid}", on_click=delete_cell, args=(i,))
        b[4].button(
            "M↔C", key=f"ty_{cid}",
            on_click=lambda c=cell: c.update(type="markdown" if c["type"] == "code" else "code"),
        )

        if cell["type"] == "markdown":
            st.markdown(get_src(cell))
        for kind, data in cell["outputs"]:
            render_output(kind, data)

c1, c2, _ = st.columns([1, 1, 6])
c1.button("+ Code", on_click=add_cell, args=("code",))
c2.button("+ Markdown", on_click=add_cell, args=("markdown",))
