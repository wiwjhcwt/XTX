"""Derive facts from a bounded subset of Python interval conditions."""

import ast
from dataclasses import dataclass
import re


TOPIC = re.compile(r"重叠|相邻|紧邻|相交|区间|时段|overlap|interval|adjacent|disjoint", re.I)
START = re.compile(r"(?:^|_)(?:start|begin)(?:$|_)", re.I)
END = re.compile(r"(?:^|_)(?:end|stop|finish)(?:$|_)", re.I)


def name(node):
    return node.id if isinstance(node, ast.Name) else ""


def field(node, item):
    if isinstance(node, ast.Subscript) and name(node.value) == item and isinstance(node.slice, ast.Constant):
        return node.slice.value if isinstance(node.slice.value, str) else ""
    return ""


@dataclass(frozen=True)
class IntervalPredicate:
    function: str
    start: str
    end: str
    old_start: str
    old_end: str
    start_inclusive: bool
    end_inclusive: bool
    group_condition: str
    rejects_invalid: bool
    first_line: int
    last_line: int

    def matches(self, start, end, old_start, old_end):
        """Evaluate the extracted comparators on scalar values, never student code."""
        left = start <= old_end if self.start_inclusive else start < old_end
        right = end >= old_start if self.end_inclusive else end > old_start
        return left and right

    def describe(self):
        left = "<=" if self.start_inclusive else "<"
        right = ">=" if self.end_inclusive else ">"
        scope = f"命中还要求 {self.group_condition}。在该条件成立时，" if self.group_condition else ""
        cases = (
            ("有正长度交集", 1, 3, 2, 4),
            ("左侧相邻，仅端点相等", 1, 2, 2, 4),
            ("右侧相邻，仅端点相等", 4, 5, 2, 4),
            ("相互分离", 0, 1, 2, 4),
        )
        examples = "、".join(f"{label}时为{'真' if self.matches(*values) else '假'}" for label, *values in cases)
        invalid = "函数在起点大于或等于终点时先抛出异常。" if self.rejects_invalid else ""
        return (f"{self.function} 的区间条件为 {self.start} {left} {self.old_end} 且 "
                f"{self.end} {right} {self.old_start}。{scope}对有效数值区间静态推导，{examples}。"
                f"{invalid}实际运行与测试结果待核验。")


def predicate(function):
    if (function.decorator_list or function.args.vararg or function.args.kwarg or
            not isinstance(function.body[-1], ast.Return)):
        return None
    ordered_parameters = [arg.arg for arg in function.args.posonlyargs + function.args.args + function.args.kwonlyargs]
    parameters = set(ordered_parameters)
    condition = function.body[-1].value
    item = ""
    if isinstance(condition, ast.Call):
        if name(condition.func) != "any" or "any" in parameters or condition.keywords or len(condition.args) != 1:
            return None
        generator = condition.args[0]
        if not isinstance(generator, ast.GeneratorExp) or len(generator.generators) != 1:
            return None
        loop = generator.generators[0]
        item = name(loop.target)
        if not item or item in parameters or name(loop.iter) not in parameters or loop.ifs or loop.is_async:
            return None
        condition = generator.elt
    if not isinstance(condition, ast.BoolOp) or not isinstance(condition.op, ast.And):
        return None
    current_start = current_end = ""
    if not item:
        # In the four-argument form, orient the comparison to the first complete endpoint pair.
        if len(ordered_parameters) != 4:
            return None
        current_start = next((arg for arg in ordered_parameters if START.search(arg)), "")
        current_end = next((arg for arg in ordered_parameters
                            if END.search(arg) and END.sub("", arg) == START.sub("", current_start)), "")
        if not current_start or not current_end:
            return None

    bounds = {}
    group = ""
    for part in condition.values:
        if not isinstance(part, ast.Compare) or len(part.ops) != 1:
            return None
        left, right, op = part.left, part.comparators[0], part.ops[0]
        if isinstance(op, (ast.Gt, ast.GtE)):
            left, right = right, left
        if item and isinstance(op, ast.Eq):
            if ((name(left) in parameters and field(right, item)) or
                    (name(right) in parameters and field(left, item))) and not group:
                group = ast.unparse(part)
                continue
            return None
        if not isinstance(op, (ast.Lt, ast.LtE, ast.Gt, ast.GtE)):
            return None
        lhs, rhs = name(left), name(right)
        old_lhs = field(left, item) if item else (lhs if lhs in parameters else "")
        old_rhs = field(right, item) if item else (rhs if rhs in parameters else "")
        inclusive = isinstance(op, (ast.LtE, ast.GtE))
        if (lhs in parameters and (item or lhs == current_start) and START.search(lhs) and END.search(old_rhs)):
            key, value = "start", (lhs, ast.unparse(right), inclusive)
        elif (rhs in parameters and (item or rhs == current_end) and END.search(rhs) and START.search(old_lhs)):
            key, value = "end", (rhs, ast.unparse(left), inclusive)
        else:
            return None
        if key in bounds:
            return None
        bounds[key] = value
    if len(bounds) != 2:
        return None
    start, old_end, start_inclusive = bounds["start"]
    end, old_start, end_inclusive = bounds["end"]
    if len({start, end, old_start, old_end}) != 4:
        return None
    if not item:
        pairs = ((start, end), (old_start, old_end))
        # Both comparisons must relate the same two argument pairs.
        if any(START.sub("", a) != END.sub("", b) for a, b in pairs):
            return None
    rejects = len(function.body) == 2 and invalid_guard(function.body[0], start, end)
    if len(function.body) != 1 and not rejects:
        return None
    return IntervalPredicate(function.name, start, end, old_start, old_end,
                             start_inclusive, end_inclusive, group, rejects, function.lineno, function.end_lineno)


def invalid_guard(node, start, end):
    if not isinstance(node, ast.If) or node.orelse or len(node.body) != 1 or not isinstance(node.body[0], ast.Raise):
        return False
    test = node.test
    return (isinstance(test, ast.Compare) and len(test.ops) == 1 and name(test.left) == start
            and name(test.comparators[0]) == end and isinstance(test.ops[0], ast.GtE))


def cited_predicates(lines, first_line, last_line, *, return_only=False):
    """Find supported predicates covered by a function or its entire return."""
    if len(lines) > 1500 or sum(map(len, lines)) > 16000:
        return []
    try:
        tree = ast.parse("\n".join(lines))
        return [result for node in tree.body
                if isinstance(node, ast.FunctionDef)
                and first_line <= (node.body[-1].lineno if return_only else node.lineno)
                and node.end_lineno <= last_line
                and (result := predicate(node))]
    except (SyntaxError, RecursionError):
        return []
