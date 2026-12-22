"""One bounded, in-process parent. Specialists have narrow read capabilities and no publisher."""
import asyncio
from collections import Counter
from copy import deepcopy
import json
import time

from . import basket_review, context, skills, specialists
from .catalog import with_snapshot
from . import supervisor_order, supervisor_policy, supervisor_product
from .model_budget import ModelBudget
from .supervisor_answer import render
from .supervisor_plan import plan_for, project

TOOLS = {
    "order": frozenset(("list_my_orders", "get_my_order")),
    "policy": frozenset(("search_policies", "get_policy_source")),
    "product": frozenset(("search_products", "get_product", "compare_products")),
}
LIMIT = 8
DEADLINE_MS = 90000


class Supervisor:
    def __init__(self, message, call, emit, *, preferences=None, prior=None, task=None,
                 budget=None, live_readback=False, planner=None, deadline=None, harness=None):
        self.plan = plan_for(message, task)
        if self.plan is None:
            raise ValueError("unsupported_intent")
        self.harness = harness
        self._second_query = None
        self.planner = planner
        self.deadline = deadline
        self.topic = ("after_sale_eligibility" if "资格" in message or "条件" in message
                      else "after_sale_application")
        self.preferences = project(preferences, self.plan, task or {})
        self.transport, self.emit = call, emit
        self.live_readback = live_readback
        self.budget = budget or ModelBudget()
        prior = prior or {}
        if budget and prior:
            raise ValueError("two_budget_sources")
        self.started = time.monotonic() - prior.get("elapsed_ms", 0) / 1000
        self.calls = Counter(prior.get("tool_counts", {}))
        if prior:
            self.budget.attempts = prior.get("model_requests", 0)
            self.budget.reported_tokens = prior.get("reported_tokens", 0)
        self.tickets = {}
        self.children = {}
        self.replans = 0
        self.accepted = []
        self.result_id = {role: role for role in TOOLS}
        self.finished = set()
        self.roles = []
        self.cancelled = []
        self.halt = None
        self.closed = False
        self._direct = None
        self.dispatched = False
        self._reserved = set()
        self._stopped = asyncio.Event()

    @property
    def remaining_calls(self):
        return LIMIT - self.calls.total()

    @property
    def elapsed(self):
        return int((time.monotonic() - self.started) * 1000)

    def trace(self, phase, role="parent", **detail):
        if not self.halt and not self.closed:
            self.emit("supervisor", {"phase":phase, "role":role, "elapsed_ms":self.elapsed,
                      "tool_calls":self.calls.total(), "policy_searches":self.calls["search_policies"],
                      "replans":self.replans, **detail})

    def _guard(self):
        if self.closed or self.halt:
            raise ValueError("run_closed")
        if self.elapsed >= DEADLINE_MS:
            self.stop("timeout")
            raise TimeoutError()

    def reserve_model(self, role, requested_output):
        self._guard()
        if role not in TOOLS or role in self.tickets:
            raise ValueError("invalid_reservation")
        ticket = self.budget.admit(requested_output)
        self.tickets[role] = ticket
        return ticket

    def settle_model(self, role, reported_tokens):
        return self.budget.settle(self.tickets.pop(role), {"total_tokens":reported_tokens})

    def stop(self, reason):
        if self.halt or self.closed:
            return
        self.halt = reason
        self._stopped.set()
        if self._direct and not self._direct.done():
            self._direct.cancel()
        for role, worker in self.children.items():
            if not worker.done():
                self.cancelled.append(role)
                worker.cancel()

    def accept(self, role, result_id):
        if (self.halt or self.closed or role not in self.roles or role in self.finished
                or self.result_id.get(role) != result_id or result_id in self.accepted):
            return False
        self.finished.add(role)
        self.accepted.append(result_id)
        return True

    def retry(self):
        if self.replans or self.calls["search_policies"] >= 2 or self.calls.total() >= LIMIT:
            return False
        self.replans += 1
        self.trace("retry", "policy")
        return True

    async def call(self, role, name, args):
        if name not in TOOLS.get(role, ()):
            raise ValueError("forbidden_tool")
        if name == "search_policies" and self.calls[name] >= 2:
            raise ValueError("policy_search_limit")
        self._guard()
        # Reserve one initial call per parallel branch before yielding. All
        # subsequent admissions are synchronous on the same event loop.
        self._reserved.discard(role)
        if self.calls.total() + len(self._reserved) >= LIMIT:
            raise ValueError("tool_limit")
        self.calls[name] += 1
        token = f"supervisor:{self.calls.total()}"
        event = {"name":name, "tool_call_id":token}
        self.emit("tool", {**event, "status":"started"})
        try:
            response = await self.transport(name, args)
            self._guard()
        except Exception:
            if not self.halt:
                self.emit("tool", {**event, "status":"failed"})
            raise
        self.emit("tool", {**event, "status":"completed"})
        return response

    async def _policy(self, read):
        if self.planner is None:
            return await self._lookup(read, tuple(supervisor_policy.QUERIES))

        def receipt(state, reason):
            self._guard()
            self.emit("delegation", {"protocol": "a2a/1.0", "state": state,
                      "elapsed_ms": self.elapsed, **({"reason": reason} if reason else {})})

        local_end = asyncio.get_running_loop().time() + (DEADLINE_MS - self.elapsed) / 1000
        end = min(local_end, self.deadline) if self.deadline is not None else local_end
        templates = await self.planner.choose(self.topic, end, receipt)
        self._guard()
        return await self._lookup(read, templates)

    async def _lookup(self, read, templates):
        if self.harness is None:
            return await supervisor_policy.lookup(read, self.retry, templates=templates)
        self._second_query = tuple(reversed(templates))
        return await supervisor_policy.lookup(read, lambda: False, templates=templates)

    def can_supplement(self):
        # Reserve two reads for the alternate query and a final publication check.
        return (not self.replans and self._second_query and self.calls["search_policies"] == 1
                and self.calls.total() + 2 + int(self.live_readback) <= LIMIT)

    async def supplement(self):
        async def read(name, args):
            return await self.call("policy", name, args)
        self.trace("retry", "policy")
        self._direct = asyncio.create_task(supervisor_policy.lookup(
            read, lambda: False, templates=self._second_query))
        result = await self._direct
        self.trace("blocked" if result["gaps"] else "completed", "policy", gaps=result["gaps"])
        return result

    async def _worker(self, role, **params):
        async def read(tool, arguments):
            return await self.call(role, tool, arguments)

        try:
            if role == "order":
                data = await supervisor_order.lookup(read, order_id=self.plan.order_id,
                                                    replacement=self.plan.replacement, sku=self.plan.sku)
            elif role == "policy":
                data = await self._policy(read)
            else:
                data = await supervisor_product.select(read, **params)
            if set(data) != {"facts", "evidence", "gaps"}:
                raise ValueError("unexpected_role_fields")
            phase = "blocked" if data["gaps"] else "completed"
        except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, RuntimeError):
            phase = "failed"
            gap = {"order":"order_unavailable", "product":"product_unavailable",
                   "policy":"effective_policy"}[role]
            data = {"facts":{}, "gaps":[gap], "evidence":[]}
        if self.accept(role, self.result_id[role]):
            self.trace(phase, role, gaps=data["gaps"])
            return data
        raise asyncio.CancelledError

    async def _group(self, roles, **params):
        self._guard()
        if (len(set(roles)) != len(roles) or any(r in self.roles for r in roles)
                or self.calls.total() + len(roles) > LIMIT):
            raise ValueError("dispatch_limit")
        self._reserved.update(roles)
        for role in roles:
            self.roles.append(role)
            self.trace("started", role, depends_on=["order"] if role == "product" else [])
            self.children[role] = asyncio.create_task(self._worker(role, **params))
        return await asyncio.gather(*(self.children[r] for r in roles))

    def _summary(self):
        return dict(roles=list(self.roles), tool_counts=dict(self.calls), model_requests=self.budget.attempts,
                    reported_tokens=self.budget.reported_tokens, policy_searches=self.calls["search_policies"],
                    replans=self.replans, cancel_roles=list(self.cancelled))

    async def _collect(self, result):
        plan = self.plan
        if self.harness:
            initial = await self.harness.initial(self)
        else:
            initial = await self._group(plan.initial) if plan.initial else []
        if initial:
            order, *policy = initial
            result.update(order["facts"])
            result["missing"].extend(order["gaps"])
            if policy:
                result["sources"] = policy[0]["evidence"]
                result["missing"].extend(policy[0]["gaps"])
                result["policy_citations"] = [hit["citation_id"] for hit in result["sources"]]
        if plan.branch == "parallel":
            if not result["visible_orders"] and not result["sources"]:
                result.update(branch="partial", outcome="unavailable")
            elif "effective_policy" in result["missing"]:
                result.update(branch="partial", outcome="order_only_policy_gap")
            elif result["missing"]:
                result.update(branch="partial", outcome="partial")
            else:
                result["outcome"] = "owned_orders_and_policy"
            return

        cap = plan.cap
        if cap == 0:
            result.update(branch="clarify", outcome="ask_budget")
            result["missing"].append("budget_limit")
            return
        if plan.replacement:
            if cap is not None and not plan.ratio and "item_paid_cents" in result["missing"]:
                result["missing"].remove("item_paid_cents")
            missing = next((k for k in result["missing"] if k != "effective_policy"), None)
            if missing:
                self.trace("blocked", "product", gaps=[missing], depends_on=["order"])
                result.update(branch="clarify", outcome={
                    "unique_order":"ask_order", "unique_item":"ask_item", "item_paid_cents":"ask_budget",
                    "capacity_ml":"ask_capacity"}.get(missing,"unavailable"))
                return
            result["capacity_gt_ml"] = result["capacity_ml"]
            if cap is None or plan.ratio:
                if not plan.ratio:
                    result.update(branch="clarify", outcome="ask_budget")
                    result["missing"].append("budget_limit")
                    self.trace("blocked", "product", gaps=["budget_limit"], depends_on=["order"])
                    return
                relative = result["item_paid_cents"] * plan.ratio // 100
                if cap is None or relative <= cap:
                    cap = relative
                    result["budget_basis"] = "verified_item_paid_cents"
        if self.calls.total() + (2 if plan.replacement or self.live_readback else 1) > LIMIT:
            result.update(branch="partial",outcome="partial")
            result["missing"].append("budget_limit")
            self.trace("blocked", "product", gaps=["budget_limit"])
            return
        if self.harness:
            await self.harness.before_product(self)
        result["max_price_cents"] = cap
        result["applied_preferences"] = dict(self.preferences)
        filters = dict(self.preferences)
        if plan.avoid:
            filters["avoid_material"] = plan.avoid
        params = dict(cap=cap, capacity=result["capacity_gt_ml"], previous=result.get("product_id"),
                      preferences=filters, required=plan.required)
        if plan.branch == "direct":
            # No specialist delegation on a simple search. Online results
            # receive the additional host snapshot check before publication.
            async def direct(name, args):
                return await self.call("product",name,args)
            self._direct = asyncio.create_task(
                supervisor_product.select(direct, readback=self.live_readback, **params))
            product = await self._direct
        else:
            product, = await self._group(("product",), **params)
        result.update(product["facts"])
        result["products"] = product["evidence"]
        result["missing"].extend(product["gaps"])
        result["outcome"] = ("explain_and_" if plan.policy else "") + (
            "recommend" if result["recommend"] else "no_match")
        if result["missing"]:
            result.update(branch="partial",outcome="partial")

    async def run(self, *, resume=False):
        if self.dispatched:
            raise ValueError("already_dispatched")
        self.dispatched = True
        plan = self.plan
        self.trace("plan", branch=self.harness.strategy if self.harness else plan.branch, roles=list(plan.initial) + (["product"] if plan.replacement else []))
        blank = dict(visible_orders=[], verified_order=None, selected_sku=None,
                     recommend=[], exclude={}, policy_citations=[], sources=[], products=[],
                     max_price_cents=None, capacity_gt_ml=None, budget_basis=None, applied_preferences={})
        result = {**blank, "branch":plan.branch, "missing":[]}
        try:
            async with asyncio.timeout(max(0, (DEADLINE_MS-self.elapsed)/1000)):
                if resume:
                    # In-flight accounting replay: never reissue a previously dispatched read.
                    for role in plan.initial:
                        self.roles.append(role)
                        self.trace("started", role)
                    await self._stopped.wait()
                else:
                    await self._collect(result)
                    if self.live_readback and result["sources"] and not self.halt:
                        try:
                            async def read(name, args):
                                return await self.call("policy", name, args)
                            await supervisor_policy.revalidate(read, result["sources"][0])
                        except (ValueError, OSError, KeyError, TypeError, RuntimeError):
                            result.update(branch="partial", outcome="partial", sources=[],policy_citations=[])
                            result["missing"].append("effective_policy")
                            self.trace("blocked", "policy", gaps=["effective_policy"])
                if not self.halt:
                    self._guard()
                    if self.harness:
                        self.harness.finish(self, result)
                    answer = render(result, plan)
                    self.trace("merged", branch=result["branch"], outcome=result["outcome"], gaps=result["missing"])
                    return {**result, **self._summary(), "terminal":"COMPLETED", "answer":answer}
        except asyncio.CancelledError:
            if not self.halt:
                self.stop("cancel")
                raise
        except TimeoutError:
            self.stop("timeout")
        finally:
            self.closed = True
            for child in self.children.values():
                if not child.done():
                    child.cancel()
            if self.children:
                await asyncio.gather(*self.children.values(), return_exceptions=True)
        timeout = self.halt == "timeout"
        return {**blank, **self._summary(), "branch":self.halt, "missing":[],
                "terminal":"FAILED" if timeout else "STOPPED", "answer":"",
                "outcome":"deadline_exceeded" if timeout else "cancelled"}


_READ_ERRORS = (ValueError, TypeError, LookupError, AttributeError, OSError, RuntimeError)


def _encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


class BasketSupervisor:
    """Read-only host. Same checks and limits even when all advisors are off."""

    MODES = ("single", "fixed", "on_demand")
    READS = frozenset(("get_product", "search_policies", "get_policy_source"))
    HANDOFF_LIMIT = 4096

    def __init__(self, call, emit, *, mode="single", planner=None, deadline=None):
        if mode not in self.MODES:
            raise ValueError("unknown_review_mode")
        self.mode = mode
        self.transport, self.emit = call, emit
        self.planner, self.deadline = planner, deadline
        self.counts = Counter()
        self.roles = {}
        self.handoff_tokens = 0
        self.started = None
        self.closed = False

    def _guard(self):
        if self.closed or self.started is None:
            raise ValueError("review_closed")
        if asyncio.get_running_loop().time() >= self.deadline:
            raise TimeoutError()
        if asyncio.current_task().cancelling():
            raise asyncio.CancelledError

    def _trace(self, phase, role="parent", **detail):
        self._guard()
        self.emit("supervisor", dict(phase=phase, role=role, branch="basket_" + self.mode,
                                     elapsed_ms=int(1000*(asyncio.get_running_loop().time()-self.started)),
                                     tool_calls=self.counts.total(), policy_searches=self.counts["search_policies"],
                                     **detail))

    async def _read(self, name, args):
        self._guard()
        if (name not in self.READS or self.counts.total() >= LIMIT
                or (name == "search_policies" and self.counts[name] >= 2)):
            raise ValueError("invalid_review_read")
        self.counts[name] += 1
        event = dict(name=name, tool_call_id=f"review:{self.counts.total()}")
        self.emit("tool", dict(event, status="started"))
        try:
            # Detach each observed snapshot, including when a client reuses a buffer.
            result = deepcopy(await self.transport(name, args))
            self._guard()
        except Exception:
            self._guard()
            self.emit("tool", dict(event, status="failed"))
            raise
        self.emit("tool", dict(event, status="completed"))
        return result

    def _review(self, role, needed, project, verify):
        """Role output may be used only after an exact, independent host check."""
        self._guard()
        if self.mode == "single" or (self.mode == "on_demand" and not needed):
            return verify()
        skill = skills.specialist(role)
        if role in self.roles:
            raise ValueError("duplicate_role")
        self.roles[role] = "rejected"
        self._trace("started", role, skill_version=skill.version)
        raw = _encode(project())
        charge = context.estimate_tokens(raw)
        # Reserve a bounded reply even on errors. All inputs are primitive copies.
        proposal = None
        if self.handoff_tokens + charge + 128 <= self.HANDOFF_LIMIT:
            self.handoff_tokens += charge
            try:
                reply = _encode(specialists.advise(role, json.loads(raw)))
                size = context.estimate_tokens(reply)
                self.handoff_tokens += min(size, 128)
                if size <= 128:
                    proposal = reply
            except (ValueError, TypeError, KeyError, ArithmeticError, RuntimeError, OSError):
                self.handoff_tokens += 128
        else:
            self.roles[role] = "budget"
        expected = verify()
        if proposal == _encode(expected):
            self.roles[role] = "accepted"
            self._trace("completed", role)
            return json.loads(proposal)
        self._trace("blocked", role)
        return expected

    async def _products(self, request):
        quantities = [qty for _, qty in request.lines]
        rows, options, seen = {}, {}, set()
        for pid, _ in request.lines:
            if pid not in rows:
                row = (await self._read("get_product", {"product_id":pid}))["product"]
                options[pid] = basket_review.offers(row, pid)
                if seen.intersection(options[pid]):
                    raise ValueError("inconsistent_sku_owner")
                seen.update(options[pid])
                rows[pid] = row
        groups = [options[pid] for pid, _ in request.lines]
        picks = self._review("candidate", any(len(g) > 1 for g in groups),
                             lambda: basket_review.candidate_view(groups, quantities),
                             lambda: basket_review.cheapest(groups, quantities))["picks"]
        if not picks:
            return dict(basket="stock", picks=[], total=None), rows
        pairs = [(group[pick], n) for group, pick, n in zip(groups, picks, quantities, strict=True)]
        cap = request.cap
        check = self._review("budget", cap is not None or sum(quantities) > 1,
                             lambda: basket_review.cost_view(pairs, cap),
                             lambda: basket_review.total(pairs, cap))
        return dict(basket=check["status"], picks=picks, total=check["total"]), rows

    async def _policy(self):
        def receipt(state, reason):
            self._guard()
            self.emit("delegation", dict(protocol="a2a/1.0", state=state,
                                         **({"reason":reason} if reason else {})))

        templates = tuple(supervisor_policy.QUERIES)
        if self.planner:
            templates = await self.planner.choose(basket_review.TOPIC, self.deadline, receipt)
            self._guard()
            if len(templates) != 2 or set(templates) != set(supervisor_policy.QUERIES):
                return "gap", None
        epoch, match, claims, conflict = None, None, [], False
        for key in templates:
            response = await self._read("search_policies", {"query":supervisor_policy.QUERIES[key]})
            current = response["retrieval"]["epoch"]
            if type(current) is not int or current < 0 or (epoch is not None and current != epoch):
                return "gap", None
            epoch = current
            claims, conflict, match = basket_review.inspect_hits(response["evidence"])
            if conflict or match:
                break
        decision = self._review("policy", len(claims) != 1 or conflict,
                                lambda: {"claims":claims},
                                lambda: {"conflicts":[basket_review.TOPIC] if conflict else []})
        if decision["conflicts"]:
            return "conflict", None
        return "gap", match

    async def _collect(self, request):
        decision = dict(basket="none", picks=[], total=None, policy="none")
        rows, sources, match = {}, [], None
        if not request:
            decision["basket"] = "unavailable"
            return decision, rows, sources
        if request.lines:
            try:
                facts, rows = await self._products(request)
                decision.update(facts)
            except _READ_ERRORS:
                self._guard()
                decision["basket"] = "unavailable"
        if request.policy:
            try:
                decision["policy"], match = await self._policy()
            except _READ_ERRORS:
                self._guard()
                decision["policy"] = "gap"
        # Neither a previous task nor an advisor can supply publication evidence.
        try:
            for pid, row in rows.items():
                latest = (await self._read("get_product", {"product_id":pid}))["product"]
                if latest != row or with_snapshot(latest) != row:
                    raise ValueError("changed")
        except _READ_ERRORS:
            self._guard()
            rows = {}
            decision.update(basket="unavailable", picks=[], total=None)
        if match:
            try:
                sources = [await basket_review.verify(self._read, match)]
                decision["policy"] = "verified"
            except _READ_ERRORS:
                self._guard()
                decision["policy"] = "gap"
        return decision, rows if decision["picks"] else {}, sources

    async def run(self, query, recent):
        if self.started is not None:
            raise ValueError("already_dispatched")
        self.started = asyncio.get_running_loop().time()
        end = self.started + DEADLINE_MS/1000
        self.deadline = min(end, self.deadline) if self.deadline is not None else end
        try:
            async with asyncio.timeout_at(self.deadline):
                self._trace("plan")
                request = basket_review.parse(query, recent)
                decision, rows, sources = await self._collect(request)
                answer = basket_review.render(request, decision, sources, rows)
                partial = decision["basket"] == "unavailable" or decision["policy"] in ("gap","conflict")
                self._trace("merged", outcome="partial" if partial else "reviewed")
                selection = []
                if rows:
                    selection = [dict(evidence_id=f"G{pid}", sku_id=sku, quantity=qty)
                                 for (pid,qty),sku in zip(request.lines, decision["picks"], strict=True)]
                return dict(decision=decision, products=list(rows.values()), selection=selection,
                            sources=sources, answer=answer,
                            usage=dict(roles=dict(self.roles), calls=self.counts.total(),
                                       tool_counts=dict(self.counts), handoff_tokens=self.handoff_tokens,
                                       model_tokens=0))
        finally:
            self.closed = True
