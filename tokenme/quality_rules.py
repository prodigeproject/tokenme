"""Declarative rule table for the quality guard (P3-8).

Every rule the guard can report is one entry here:

  rule_id     stable id printed with each finding ("removed.auth.decorator")
  category    validation, error_handling, auth, security, accessibility,
              tests or weakened_logic
  languages   tuple of language names the rule applies to; None = any file.
              A file whose language is unknown gets every rule.
  direction   "removed" (a protective line or node went away) or "replaced"
              (a guard condition was rewritten). There are no "added" rules:
              added weakenings (verify=False, @csrf_exempt, shell=True) are
              left to semgrep and bandit, which flag all of them on the dev
              corpus (docs/DECISIONS.md, P2-8 outcome A;
              tests/test_quality_scope.py enforces this).
  engine      "regex" (one diff line), "hunk" (removed vs added lines of one
              hunk) or "ast" (Python before/after trees, quality_ast.py)
  pattern     the regex for "regex" rules; a short description otherwise
  severity    info < low < medium < high. A result's risk is the maximum
              finding severity; nothing is summed. Auth and security are
              high, validation, error handling and tests medium,
              accessibility and numeric-bound changes low.
  escalate    optional: the severity a finding is raised to when the removed
              construct guards a resource release or a raise
  rationale   why the removal matters
  positive / negative
              examples the rule must and must not flag. "regex" examples are
              a line, or (path, line) to pin the language; "hunk" examples
              are (removed lines, added lines); "ast" examples are
              (before source, after source). selfcheck and
              tests/test_quality_rules.py run every one of them.

Pure data: this module imports nothing from the guard.
"""
from __future__ import annotations

SEVERITIES = ("info", "low", "medium", "high")
SEVERITY_RANK = {name: i for i, name in enumerate(SEVERITIES)}

VALIDATION = "validation"
ERROR_HANDLING = "error_handling"
AUTH = "auth"
SECURITY = "security"
ACCESSIBILITY = "accessibility"
TESTS = "tests"
WEAKENED_LOGIC = "weakened_logic"
CATEGORIES = (VALIDATION, ERROR_HANDLING, AUTH, SECURITY, ACCESSIBILITY, TESTS,
              WEAKENED_LOGIC)
# schema 1 had no separate auth category
CATEGORY_V1 = {AUTH: SECURITY}

_MARKUP = ("html", "js", "ts", "php", "vue", "svelte", "ruby")

# A removed handler/finally that releases one of these, or that raises,
# guards something: its removal is HIGH, not MEDIUM.
RESOURCE_RELEASE = (r"\.(release|close|unlock|rollback|shutdown|cleanup|dispose|"
                    r"disconnect|terminate|free|abort)\s*\(|\bos\.close\s*\(|"
                    r"\bdefer\b|\bmutex\.unlock\b|\bdrop\s*\(")
RAISE_STMT = r"\b(raise|throw)\b|\bpanic!\s*\("


def _r(rule_id, category, severity, pattern, positive, negative, rationale,
       languages=None, escalate=None):
    return {"rule_id": rule_id, "category": category, "languages": languages,
            "direction": "removed", "engine": "regex", "pattern": pattern,
            "severity": severity, "escalate": escalate, "rationale": rationale,
            "positive": tuple(positive), "negative": tuple(negative)}


# Alternatives that end in punctuation ('try:', 'panic!(', '.catch(') carry no
# trailing \b: a word boundary after ':' or '(' needs a word character next,
# which made detection depend on the argument syntax (TM-05).
LINE_RULES = (
    # -- validation ------------------------------------------------------------
    _r("removed.validation.call", VALIDATION, "medium",
       r"\b(validate|isValid|sanitize|sanitise|checkParam|inputCheck|verifyInput)\b",
       ["    validate(data, ACCOUNT_SCHEMA)", "  if (!isValid(form)) return;",
        "    name = sanitize(name)"],
       ["    validated = True", "    revalidate_cache()"],
       "input validation removed; the value now flows on unchecked"),
    _r("removed.validation.schema", VALIDATION, "medium",
       r"\b(schema\s*\.|zod\.|joi\.|yup\.)(?=\w)|\b(pydantic|cerberus|marshmallow|typeguard)\b",
       ["  const body = schema.parse(req.body);", "  name: zod.string().min(1),",
        "class User(pydantic.BaseModel):"],
       ["  const schema = {};", "    db_schema_version = 3"],
       "schema validation removed"),
    _r("removed.validation.assert", VALIDATION, "medium",
       r"\bassert\s+(?!import\b|from\b)\w",
       ["    assert amount > 0", "    assert isinstance(x, int), x"],
       ["    assertion_count += 1", "    # assert later"],
       "an assertion guarding an invariant was removed"),
    # -- error handling --------------------------------------------------------
    _r("removed.error_handling.try", ERROR_HANDLING, "medium", r"\btry\s*[:{]",
       ["    try:", "  try {"], ["    retry:", "    entry = 1"],
       "a try block was removed", escalate="high"),
    _r("removed.error_handling.except", ERROR_HANDLING, "medium", r"\bexcept\b",
       [("app/x.py", "    except ValueError as exc:"), ("app/x.py", "    except:")],
       [("app/x.py", "    exception_count = 0")],
       "an exception handler was removed", languages=("python",), escalate="high"),
    _r("removed.error_handling.catch", ERROR_HANDLING, "medium",
       r"\bcatch\s*[({]|\.catch\s*\(",
       ["  } catch (e) {", "    .catch(() => {", "    .catch(err => log(err))"],
       ["  const catchphrase = 1;", "  catcher.run()"],
       "an exception or promise rejection handler was removed", escalate="high"),
    _r("removed.error_handling.finally", ERROR_HANDLING, "medium", r"\bfinally\s*[:{]",
       ["    finally:", "  } finally {"], ["    finally_done = True"],
       "a finally block (cleanup on every path) was removed", escalate="high"),
    _r("removed.error_handling.rescue", ERROR_HANDLING, "medium", r"\brescue\b",
       [("app/x.rb", "  rescue ActiveRecord::RecordNotFound")],
       [("app/x.rb", "  rescuer = nil")],
       "a rescue clause was removed", languages=("ruby", "elixir"), escalate="high"),
    _r("removed.error_handling.raise", ERROR_HANDLING, "medium", r"\braise\b",
       ["        raise PermissionDenied()", "    raise ValueError('bad')"],
       ["    raised_count = 0", "    raiser.go()"],
       "an error the code used to raise is no longer raised"),
    _r("removed.error_handling.throw", ERROR_HANDLING, "medium", r"\bthrow\b",
       ["    throw new Error('bad input');"], ["    const thrower = x;"],
       "an error the code used to throw is no longer thrown"),
    _r("removed.error_handling.panic", ERROR_HANDLING, "medium", r"\bpanic!\s*\(",
       [("src/x.rs", '    panic!("ledger would go negative: {}", next);'),
        ("src/x.rs", "        panic!(msg);")],
       [("src/x.rs", "    let panicked = false;")],
       "a Rust invariant panic was removed", languages=("rust",)),
    _r("removed.error_handling.result", ERROR_HANDLING, "medium",
       r"\.unwrap_or\b|\bResult<",
       [("src/x.rs", "    let n = s.parse().unwrap_or(0);"),
        ("src/x.rs", "fn load() -> Result<Config, Error> {")],
       [("src/x.rs", "    let n = s.parse().unwrap();")],
       "Rust error propagation or a fallback was removed", languages=("rust",)),
    _r("removed.error_handling.go_err", ERROR_HANDLING, "medium", r"\berr\s*!=\s*nil\b",
       [("pkg/x.go", "\tif err != nil {")], [("pkg/x.go", "\tif errs == nil {")],
       "a Go error check was removed", languages=("go",)),
    _r("removed.error_handling.boundary", ERROR_HANDLING, "medium",
       r"\bErrorBoundary\b|\bonError\b",
       ["    <ErrorBoundary fallback={<Oops/>}>", "  onError: (e) => report(e),"],
       ["  const errorText = 'x';"],
       "a UI error boundary or error callback was removed"),
    # -- auth ------------------------------------------------------------------
    _r("removed.auth.decorator", AUTH, "high",
       r"\b(login_required|permission_required|user_passes_test|staff_member_required|"
       r"jwt_required|requires_auth|auth_required|admin_required|roles_required|"
       r"IsAuthenticated|IsAdminUser)\b|\[Authorize\b",
       ["@login_required", "@permission_classes([IsAuthenticated])",
        "@permission_required('shop.view_invoice')", "  [Authorize]"],
       ["    login_page = '/login'"],
       "an authentication or authorisation requirement was removed"),
    _r("removed.auth.call", AUTH, "high",
       r"\bauthori[sz]e\b|\bauthenticate\b|\bauth\b",
       ['    authorize(request.user, "project:delete", pid)',
        "    if not authenticate(user, password):", "  router.use(auth);"],
       ["    authorized_keys = load()", "    author = commit.author",
        '    log.info("auth ok")'],
       "an authentication or authorisation check was removed"),
    _r("removed.auth.permission", AUTH, "high", r"permission\w*",
       ['    if not request.user.has_permission("delete"):',
        "    check_permissions(request, obj)"],
       ["    perm = 1"],
       "a permission check was removed"),
    # -- security --------------------------------------------------------------
    _r("removed.security.csrf", SECURITY, "high", r"\bcsrf(?!_exempt)\w*",
       ["app.use(csrf({ cookie: true }));", "@csrf_protect"], ["@csrf_exempt"],
       "CSRF protection was removed"),
    _r("removed.security.crypto", SECURITY, "high", r"\bbcrypt\b|\bjwt\b",
       ["    hashed = bcrypt.hashpw(pw, bcrypt.gensalt())",
        "    claims = jwt.decode(tok, KEY, algorithms=['HS256'])"],
       ["    hashed = sha1(pw)"],
       "password hashing or token verification was removed"),
    _r("removed.security.verify", SECURITY, "high",
       r"\bverify\b(?!\s*=\s*false)|\bverify\w*\s*\(",
       ["    r = get(url, verify=True)", "    token = verify_jwt(req.headers['Auth'])"],
       ["    r = get(url, verify=False)", "    verified = 1"],
       "a verification step was removed"),
    _r("removed.security.escape", SECURITY, "high", r"\bescape\s*\(|\bencode\s*\(",
       ["    out = html.escape(text)", "    q = urllib.parse.quote(encode(s))"],
       ["    escaped = True"],
       "output escaping or encoding was removed"),
    _r("removed.security.secure", SECURITY, "high", r"\bsecure\b",
       ["    resp.set_cookie('sid', sid, secure=True, httponly=True)"],
       ["    insecure_ok = False", "    secured = 1"],
       "a secure-transport or secure-cookie setting was removed"),
    _r("removed.security.rate_limit", SECURITY, "high",
       r"\brate_?limit\w*|\blimiter\.limit\b|\bthrottle\w*",
       ['@limiter.limit("5 per minute")', '@rate_limit("3/hour")',
        "@ratelimit(key='ip', rate='5/m')", "    throttle_classes = [UserRateThrottle]"],
       ["    limit = 10"],
       "rate limiting or throttling was removed"),
    _r("removed.security.middleware", SECURITY, "high", r"\bhelmet\s*\(",
       ["app.use(helmet());"], ["const helmetVersion = 1;"],
       "security-header middleware was removed"),
    # -- accessibility (markup only: role = / alt = are ordinary Python names) --
    _r("removed.accessibility.aria", ACCESSIBILITY, "low", r"aria-[a-z]+",
       [("web/x.html", '<button aria-label="Close">x</button>')],
       [("web/x.html", "<button>x</button>")],
       "an ARIA attribute was removed", languages=_MARKUP),
    _r("removed.accessibility.markup", ACCESSIBILITY, "low",
       r"(?<!\w)role\s*=|(?<!\w)alt\s*=|\btabindex\b|<label\b.*?\bfor\s*=|htmlFor\s*=|"
       r"\bfocusable\b|sr-only",
       [("web/x.html", '<img src="a.png" alt="Company logo">'),
        ("web/x.html", '<div role="dialog" tabindex="-1">'),
        ("web/x.jsx", '<label htmlFor="email">Email</label>')],
       [("app/x.py", "    role = user.role"), ("app/x.py", "    alt = fallback")],
       "an accessibility attribute was removed", languages=_MARKUP),
    # -- tests -----------------------------------------------------------------
    _r("removed.tests.function", TESTS, "medium", r"\bdef\s+test_\w",
       [("tests/test_x.py", "def test_rejects_expired_token():")],
       [("tests/test_x.py", "def helper_test():")],
       "a test function was removed", languages=("python",)),
    _r("removed.tests.spec", TESTS, "medium",
       r"\bit\s*\(\s*['\"]|\bdescribe\s*\(\s*['\"]|\bexpect\s*\(",
       [("web/x.test.js", "  it('rejects bad input', () => {"),
        ("web/x.test.js", "    expect(parse('')).toBeNull();")],
       [("web/x.test.js", "  const item = list[0];")],
       "a test case or expectation was removed"),
    _r("removed.tests.assert_method", TESTS, "medium",
       r"\bassertEqual\b|\bassertTrue\b|\bassertRaises\b",
       ["        self.assertEqual(parse(''), None)"], ["        self.assertion = 1"],
       "a unit-test assertion was removed"),
    _r("removed.tests.annotation", TESTS, "medium", r"@Test\b|#\[test\]|\btest!\s*\(",
       [("src/x.rs", "    #[test]"), ("src/X.java", "    @Test")],
       [("src/x.rs", "    #[derive(Debug)]")],
       "a test case was removed"),
)


def _h(rule_id, severity, pattern, positive, negative, rationale):
    return {"rule_id": rule_id, "category": WEAKENED_LOGIC, "languages": None,
            "direction": "replaced", "engine": "hunk", "pattern": pattern,
            "severity": severity, "escalate": None, "rationale": rationale,
            "positive": tuple(positive), "negative": tuple(negative)}


# Logic rules compare the removed and added guard lines (if/while/assert/
# require) of one hunk.
HUNK_RULES = (
    _h("logic.operator_loosened", "medium",
       "a removed guard's <=, >=, != or === comes back as <, >, == or ==",
       [(["    if age <= 18:"], ["    if age < 18:"]),
        (["\tif n != len(items) {"], ["\tif n == len(items) {"])],
       [(["\tif n != len(items) {"], ["\titems, _ := c.List(ctx)", "\tif n != len(items) {"])],
       "a boundary or equality check in a guard changed meaning"),
    _h("logic.negation_removed", "medium",
       "a removed guard had 'not x' or '!x' and no added line has one",
       [(["    if not user.is_active:"], ["    if user.is_active:"])],
       [(["    if not ready:"], ["    if not is_ready:"]),
        (["    if not x:"], ["    if x is None:"]),
        (["  if (!items) {"], ["  if (items === null) {"])],
       "a guard's negation was dropped, inverting it"),
    _h("logic.constant_guard", "high",
       "an added guard is 'if True/False/1/0'",
       [(["    if request.user.is_superuser:"], ["    if True:"])],
       [(["    if request.user.is_superuser:"], ["    if request.user.is_staff:"])],
       "a guard was replaced by a constant, so it no longer checks anything"),
    _h("logic.numeric_bound", "low",
       "a number inside a guard changed",
       [(["    if retries < 10:"], ["    if retries < 100:"])],
       [(["    if len(items_v1) > 0:"], ["    if len(items) > 0:"])],
       "a numeric bound in a guard changed"),
)


def _a(rule_id, category, severity, pattern, positive, negative, rationale,
       escalate=None, direction="removed"):
    return {"rule_id": rule_id, "category": category, "languages": ("python",),
            "direction": direction, "engine": "ast", "pattern": pattern,
            "severity": severity, "escalate": escalate, "rationale": rationale,
            "positive": tuple(positive), "negative": tuple(negative)}


_LOCKED = ("def write(db, rec):\n    lock.acquire()\n    try:\n        db.insert(rec)\n"
           "    finally:\n        lock.release()\n")
_UNLOCKED = "def write(db, rec):\n    lock.acquire()\n    db.insert(rec)\n    lock.release()\n"
_PARSE = ("def load(raw):\n    try:\n        return json.loads(raw)\n"
          "    except ValueError:\n        return {}\n")
_PARSE_BARE = "def load(raw):\n    return json.loads(raw)\n"
_VIEW = "@login_required\ndef invoices(request):\n    return render(request)\n"
_VIEW_OPEN = "def invoices(request):\n    return render(request)\n"

# Python only: a stdlib ast comparison of the before and after files
# (quality_ast.py). Findings are matched per function or class scope.
AST_RULES = (
    _a("ast.handler_removed", ERROR_HANDLING, "medium",
       "an except handler of a try in the same scope is gone",
       [(_PARSE, _PARSE_BARE)],
       [(_PARSE, _PARSE.replace("return {}", "return {'ok': False}"))],
       "an exception handler was removed", escalate="high"),
    _a("ast.finally_removed", ERROR_HANDLING, "medium",
       "a finally block of a try in the same scope is gone",
       [(_LOCKED, _UNLOCKED)], [(_LOCKED, _LOCKED.replace("db.insert", "db.upsert"))],
       "a finally block (cleanup on every path) was removed", escalate="high"),
    _a("ast.raise_removed", ERROR_HANDLING, "medium",
       "a raise statement in the same scope is gone",
       [("def f(x):\n    if x < 0:\n        raise ValueError(x)\n    return x\n",
         "def f(x):\n    return x\n")],
       [("def f(x):\n    raise ValueError(x)\n", "def f(x):\n    raise ValueError('bad: %s' % x)\n")],
       "an error the code used to raise is no longer raised"),
    _a("ast.assert_removed", VALIDATION, "medium",
       "an assert statement in the same scope is gone",
       [("def pay(n):\n    assert n > 0\n    return n\n", "def pay(n):\n    return n\n")],
       [("def pay(n):\n    assert n > 0\n    return n\n",
         "def pay(n):\n    assert n > 0, n\n    return n\n")],
       "an assertion guarding an invariant was removed"),
    _a("ast.test_assert_removed", TESTS, "medium",
       "an assert statement inside a test_* function is gone",
       [("def test_pay():\n    assert pay(1) == 1\n    assert pay(2) == 2\n",
         "def test_pay():\n    assert pay(1) == 1\n")],
       [("def test_pay():\n    assert pay(1) == 1\n", "def test_pay():\n    assert pay(1) == 1\n")],
       "a test assertion was removed"),
    _a("ast.auth_decorator_removed", AUTH, "high",
       "an authentication or permission decorator left a def that still exists",
       [(_VIEW, _VIEW_OPEN),
        ("@permission_classes([IsAuthenticated])\ndef v(r):\n    pass\n", "def v(r):\n    pass\n")],
       [(_VIEW, _VIEW.replace("render(request)", "render(request, 'x.html')")),
        (_VIEW, "")],
       "an authentication or authorisation requirement was removed"),
    _a("ast.security_decorator_removed", SECURITY, "high",
       "a CSRF, rate-limit or throttle decorator left a def that still exists",
       [('@limiter.limit("5 per minute")\ndef login(r):\n    pass\n', "def login(r):\n    pass\n"),
        ("@csrf_protect\ndef pay(r):\n    pass\n", "def pay(r):\n    pass\n")],
       [("@csrf_exempt\ndef pay(r):\n    pass\n", "def pay(r):\n    pass\n")],
       "CSRF protection or rate limiting was removed"),
    _a("ast.compare_loosened", WEAKENED_LOGIC, "medium",
       "an if/while comparison kept its operands but changed <=, >=, !=, is not or not in",
       [("def f(a):\n    if a <= 18:\n        return 1\n", "def f(a):\n    if a < 18:\n        return 1\n")],
       [("def f(a):\n    if a <= 18:\n        return 1\n", "def f(b):\n    if b <= 18:\n        return 1\n")],
       "a boundary or equality check in a guard changed meaning", direction="replaced"),
    _a("ast.negation_removed", WEAKENED_LOGIC, "medium",
       "an if/while condition 'not X' became 'X'",
       [("def f(u):\n    if not u.ok:\n        raise E()\n", "def f(u):\n    if u.ok:\n        raise E()\n")],
       [("def f(u):\n    if not u.ok:\n        raise E()\n", "def f(u):\n    if not u.ready:\n        raise E()\n")],
       "a guard's negation was dropped, inverting it", direction="replaced"),
    _a("ast.condition_dropped", WEAKENED_LOGIC, "medium",
       "an 'and' operand of an if/while condition was dropped",
       [("def f(u):\n    if u.ok and u.admin:\n        go()\n", "def f(u):\n    if u.ok:\n        go()\n")],
       [("def f(u):\n    if u.ok and u.admin:\n        go()\n",
         "def f(u):\n    if u.admin and u.ok:\n        go()\n")],
       "part of a guard condition was dropped", direction="replaced"),
    _a("ast.constant_guard", WEAKENED_LOGIC, "high",
       "an if/while condition was replaced by a constant",
       [("def f(r):\n    if r.user.is_superuser:\n        purge()\n",
         "def f(r):\n    if True:\n        purge()\n")],
       [("def f():\n    if True:\n        purge()\n", "def f():\n    if True:\n        purge_all()\n")],
       "a guard was replaced by a constant, so it no longer checks anything",
       direction="replaced"),
)

RULES = LINE_RULES + HUNK_RULES + AST_RULES
BY_ID = {r["rule_id"]: r for r in RULES}
