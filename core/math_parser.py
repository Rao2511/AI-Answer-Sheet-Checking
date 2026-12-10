"""
Symbolic & Numeric Formula Recognition Module.

Parses LaTeX / plaintext equations and mathematical expressions transcribed from
handwritten sheets and verifies symbolic or numerical equivalence against rubric
model answers without relying on brittle exact-string matches.
"""
import ast
import math
import re
from typing import Dict, List, Optional, Tuple


_SAFE_FUNCS = {
    "sqrt": math.sqrt,
    "sin": math.sin,
    "cos": math.cos,
    "tan": math.tan,
    "asin": math.asin,
    "acos": math.acos,
    "atan": math.atan,
    "log": math.log10,
    "log10": math.log10,
    "ln": math.log,
    "exp": math.exp,
    "abs": abs,
}

_SAFE_CONSTS = {
    "pi": math.pi,
    "e": math.e,
}

_UNIT_SUFFIX_RE = re.compile(
    r"\s+(?:m/s\^?2|m/s|km/h|cm|mm|km|kg|mg|mol|rad|deg|hz|kw|mw|ma|ohm|ohms|volt|volts|watt|watts|joule|joules|newton|newtons|sec|min|hr|hrs|units?|m|g|s|v|a|w|j|n|k|c)\s*$",
    re.IGNORECASE,
)


def _replace_latex_frac(expr: str) -> str:
    """Recursively converts \\frac{num}{den} and \\dfrac{num}{den} into ((num)/(den))."""
    pattern = re.compile(r"\\d?frac\s*\{")
    while True:
        m = pattern.search(expr)
        if not m:
            break
        start = m.end() - 1  # at '{'
        args = []
        pos = start
        for _ in range(2):
            if pos >= len(expr) or expr[pos] != "{":
                break
            depth = 0
            i = pos
            while i < len(expr):
                if expr[i] == "{":
                    depth += 1
                elif expr[i] == "}":
                    depth -= 1
                    if depth == 0:
                        args.append(expr[pos + 1:i])
                        pos = i + 1
                        while pos < len(expr) and expr[pos].isspace():
                            pos += 1
                        break
                i += 1
        if len(args) == 2:
            expr = expr[:m.start()] + f"(({args[0]})/({args[1]}))" + expr[pos:]
        else:
            break
    return expr


def _replace_latex_sqrt(expr: str) -> str:
    """Converts \\sqrt{x} into sqrt(x)."""
    pattern = re.compile(r"\\sqrt\s*\{")
    while True:
        m = pattern.search(expr)
        if not m:
            break
        pos = m.end() - 1
        depth = 0
        i = pos
        found = None
        while i < len(expr):
            if expr[i] == "{":
                depth += 1
            elif expr[i] == "}":
                depth -= 1
                if depth == 0:
                    found = expr[pos + 1:i]
                    pos = i + 1
                    break
            i += 1
        if found is None:
            break
        expr = expr[:m.start()] + f"sqrt({found})" + expr[pos:]
    return expr


def latex_to_python_expr(raw: str) -> str:
    """Normalizes LaTeX / handwritten math string into a Python arithmetic expression."""
    if not raw:
        return ""
    s = raw.strip()
    # Strip math delimiters
    s = s.replace("$$", "").replace("$", "").replace("\\(", "").replace("\\)", "")
    s = s.replace("\\[", "").replace("\\]", "")
    s = re.sub(r"\\boxed\{([^{}]+)\}", r"\1", s)
    s = s.replace("\\left", "").replace("\\right", "")
    s = _replace_latex_frac(s)
    s = _replace_latex_sqrt(s)
    s = re.sub(r"\\pi\b", "pi", s)
    s = re.sub(r"\\(sin|cos|tan|asin|acos|atan|ln|log|exp)\b", r"\1", s)
    s = s.replace("\\cdot", "*").replace("\\times", "*").replace("×", "*")
    s = s.replace("\\div", "/").replace("÷", "/").replace("−", "-")
    s = s.replace("{", "(").replace("}", ")")
    s = s.replace("^", "**")

    # Percentage e.g. 50% -> (50/100)
    s = re.sub(r"(\d+(?:\.\d+)?)\s*%", r"(\1/100)", s)

    # Trim trailing natural-language units (only after digits/closing parens)
    s = _UNIT_SUFFIX_RE.sub("", s).strip()

    # Insert implicit multiplication: 2x -> 2*x, 2(x+1) -> 2*(x+1), (a)(b) -> (a)*(b), x(y) -> x*(y) except known funcs
    s = re.sub(r"(\d)\s*([a-zA-Z(])", r"\1*\2", s)
    s = re.sub(r"\)\s*([a-zA-Z0-9(])", r")*\1", s)
    func_names = "|".join(sorted(_SAFE_FUNCS.keys(), key=len, reverse=True))
    s = re.sub(rf"\b(?!{func_names}\b)([a-zA-Z])\s*\(", r"\1*(", s)
    return s.strip()


def _safe_eval_node(node: ast.AST, env: Dict[str, float]) -> float:
    if isinstance(node, ast.Expression):
        return _safe_eval_node(node.body, env)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return float(node.value)
    if isinstance(node, ast.Name):
        if node.id in env:
            return float(env[node.id])
        if node.id in _SAFE_CONSTS:
            return float(_SAFE_CONSTS[node.id])
        raise ValueError(f"Unknown symbol: {node.id}")
    if isinstance(node, ast.UnaryOp):
        val = _safe_eval_node(node.operand, env)
        if isinstance(node.op, ast.UAdd):
            return +val
        if isinstance(node.op, ast.USub):
            return -val
        raise ValueError("Unsupported unary op")
    if isinstance(node, ast.BinOp):
        left = _safe_eval_node(node.left, env)
        right = _safe_eval_node(node.right, env)
        if isinstance(node.op, ast.Add):
            return left + right
        if isinstance(node.op, ast.Sub):
            return left - right
        if isinstance(node.op, ast.Mult):
            return left * right
        if isinstance(node.op, ast.Div):
            if abs(right) < 1e-12:
                raise ZeroDivisionError("Zero denominator")
            return left / right
        if isinstance(node.op, ast.Pow):
            if abs(right) > 100:
                raise ValueError("Exponent too large")
            return left ** right
        raise ValueError("Unsupported binary op")
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        fn = _SAFE_FUNCS.get(node.func.id)
        if fn and len(node.args) == 1 and not node.keywords:
            return float(fn(_safe_eval_node(node.args[0], env)))
    raise ValueError("Unsupported AST node")


def _extract_variables(tree: ast.AST) -> List[str]:
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            if node.id not in _SAFE_CONSTS and node.id not in _SAFE_FUNCS:
                if len(node.id) != 1 or not node.id.isalpha():
                    raise ValueError(f"Non-variable prose identifier: {node.id}")
                names.add(node.id)
    return sorted(names)


def parse_math_ast(raw: str) -> Optional[Tuple[ast.AST, List[str]]]:
    """Parses a math/LaTeX string into an AST and variable list, or returns None."""
    py_expr = latex_to_python_expr(raw)
    if not py_expr:
        return None
    # If an equation like "x = 5" or "dy/dx = 2x", take the RHS
    if "=" in py_expr:
        parts = [p.strip() for p in py_expr.split("=") if p.strip()]
        if parts:
            py_expr = parts[-1]
    try:
        tree = ast.parse(py_expr, mode="eval")
        variables = _extract_variables(tree)
        # Validate AST nodes with sample values before returning
        env = {v: 1.73 + i * 0.61 for i, v in enumerate(variables)}
        val = _safe_eval_node(tree, env)
        if not math.isfinite(val):
            return None
        return tree, variables
    except Exception:
        return None


def expressions_equivalent(expr_a: str, expr_b: str, tol: float = 1e-4) -> Optional[bool]:
    """
    Compares two math/LaTeX expressions numerically and symbolically (via multi-point
    identity evaluation across independent variable assignments).
    Returns True if equivalent, False if definitively unequal, None if not parseable as math.
    """
    parsed_a = parse_math_ast(expr_a)
    parsed_b = parse_math_ast(expr_b)
    if parsed_a is None or parsed_b is None:
        return None

    tree_a, vars_a = parsed_a
    tree_b, vars_b = parsed_b
    all_vars = sorted(set(vars_a) | set(vars_b))

    if not all_vars:
        try:
            va = _safe_eval_node(tree_a, {})
            vb = _safe_eval_node(tree_b, {})
            scale = max(1.0, abs(va), abs(vb))
            return abs(va - vb) <= tol * scale
        except Exception:
            return None

    sample_points = [
        {v: 1.37 + 0.41 * idx for idx, v in enumerate(all_vars)},
        {v: 2.83 + 0.53 * idx for idx, v in enumerate(all_vars)},
        {v: 0.67 + 0.29 * idx for idx, v in enumerate(all_vars)},
        {v: -1.49 - 0.37 * idx for idx, v in enumerate(all_vars)},
    ]
    matched_pts = 0
    for env in sample_points:
        try:
            va = _safe_eval_node(tree_a, env)
            vb = _safe_eval_node(tree_b, env)
            scale = max(1.0, abs(va), abs(vb))
            if abs(va - vb) > tol * scale:
                return False
            matched_pts += 1
        except Exception:
            continue
    return True if matched_pts >= 2 else None


def extract_candidate_answers(transcription: str) -> List[str]:
    """Extracts candidate final numeric/symbolic expressions from a transcribed solution."""
    if not transcription:
        return []
    candidates: List[str] = []
    # Inline/display LaTeX formulas
    for m in re.finditer(r"\$\$(.+?)\$\$|\$(.+?)\$", transcription, re.DOTALL):
        body = (m.group(1) or m.group(2) or "").strip()
        if body:
            candidates.append(body)
    # Last non-empty line or equation RHS
    lines = [ln.strip() for ln in transcription.splitlines() if ln.strip()]
    if lines:
        last_line = lines[-1]
        if "=" in last_line:
            candidates.append(last_line.split("=")[-1].strip())
        candidates.append(last_line)
    # Deduplicate preserving order
    seen = set()
    uniq = []
    for c in candidates:
        if c not in seen:
            seen.add(c)
            uniq.append(c)
    return uniq


def verify_math_answer(transcription: str, model_answer: str) -> Optional[Dict[str, object]]:
    """
    Checks whether any extracted equation/final answer in a student's transcription
    is symbolically or numerically equivalent to the model answer.
    Returns None if the model answer is prose/non-mathematical, or a dict:
      {"matched": bool, "student_expr": str, "model_expr": str}
    """
    if not model_answer or parse_math_ast(model_answer) is None:
        return None
    candidates = extract_candidate_answers(transcription)
    checked_any = False
    for cand in candidates:
        eq = expressions_equivalent(cand, model_answer)
        if eq is True:
            return {"matched": True, "student_expr": cand, "model_expr": model_answer}
        if eq is False:
            checked_any = True
    if checked_any and candidates:
        return {"matched": False, "student_expr": candidates[-1], "model_expr": model_answer}
    return None
