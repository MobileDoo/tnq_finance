import { Component, onWillStart, proxy, useProps } from "@odoo/owl";
import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { formatFloat } from "@web/core/utils/numbers";
import { Layout } from "@web/search/layout";
import { standardActionServiceProps } from "@web/webclient/actions/action_plugin";

/**
 * Viewer-aware P&L report (by project, by department or company).
 * All figures come from tnq.finance.report.get_pnl_report, which already applies scope,
 * published-only and bucket visibility on the server: this component only renders.
 */
export class OptFinancePnlReport extends Component {
    static template = "tnq_finance.PnlReport";
    static components = { Layout };
    props = useProps(standardActionServiceProps);

    setup() {
        this.orm = useService("orm");
        this.actionService = useService("action");
        const context = this.props.action.context || {};
        this.scope = context.tnq_scope || "project";
        this.state = proxy({ data: null, month: context.tnq_month || false, expanded: {}, loading: true });
        onWillStart(() => this.load());
    }

    async load() {
        this.state.loading = true;
        this.state.data = await this.orm.call("tnq.finance.report", "get_pnl_report", [
            this.scope,
            this.state.month || false,
        ]);
        this.state.month = this.state.data.month;
        this.state.loading = false;
    }

    async onMonthChange(ev) {
        this.state.month = ev.target.value;
        this.state.expanded = {};
        await this.load();
    }

    toggle(entity) {
        this.state.expanded[entity.id] = !this.state.expanded[entity.id];
    }

    isExpanded(entity) {
        return !!this.state.expanded[entity.id];
    }

    money(value) {
        if (value === null || value === undefined || value === false) {
            return "—";
        }
        const currency = this.state.data.currency;
        // management report: whole currency units, user's separators (exact amounts are in the PDF / drill-down)
        const formatted = formatFloat(value, { digits: [16, 0] });
        return currency.position === "before" ? `${currency.symbol}\u00a0${formatted}` : `${formatted}\u00a0${currency.symbol}`;
    }

    hours(value) {
        return formatFloat(value || 0, { digits: [16, 1] });
    }

    pct(value) {
        return `${formatFloat(value || 0, { digits: [16, 1] })}\u00a0%`;
    }

    delta(entity, key) {
        if (!entity.previous || entity.previous[key] === null || entity.values[key] === null) {
            return "";
        }
        const diff = entity.values[key] - entity.previous[key];
        if (key.endsWith("_pct")) {
            return `${diff >= 0 ? "+" : ""}${formatFloat(diff, { digits: [16, 1] })}\u00a0pt`;
        }
        return `${diff >= 0 ? "+" : ""}${this.money(diff)}`;
    }

    deltaClass(entity, key) {
        if (!entity.previous || entity.previous[key] === null) {
            return "text-muted";
        }
        return entity.values[key] - entity.previous[key] >= 0 ? "text-success" : "text-danger";
    }

    get colCount() {
        return 11 + (this.hasCharges ? 1 : 0) + (this.state.data.can_drilldown ? 1 : 0);
    }

    get hasCharges() {
        const data = this.state.data;
        return Boolean(data && data.entities.some((e) => e.values.charges));
    }

    hasPending(entity) {
        return Boolean(entity.values.pending_in || entity.values.pending_out);
    }

    get canOpenSuspense() {
        return ["manager", "executive"].includes(this.state.data.level);
    }

    /**
     * Breakdown rows of an entity. Autonomous units follow the "unit" structure (spec 4.4):
     * revenue by category, direct costs, GM1, internal charges (one row per rule), bench,
     * other costs, unit result. Other entities keep direct / overhead / bench rows.
     * Kinds: "section" (block title), "row" (cost or revenue line), "subtotal".
     */
    rowsOf(entity) {
        const rows = [];
        const push = (list, section, kind = "row") => {
            list.forEach((r, index) =>
                rows.push({ ...r, section, kind, uid: `${section}-${r.key || r.label}-${index}` })
            );
        };
        const v = entity.values;
        if (entity.autonomous) {
            const revenue = _t("Revenue");
            const direct = _t("Direct costs");
            const charges = _t("Internal charges");
            rows.push({ kind: "section", label: revenue, amount: v.revenue, uid: "s-revenue" });
            push(v.revenue_by_category || [], revenue);
            rows.push({ kind: "section", label: direct, amount: v.direct_total, uid: "s-direct" });
            push(entity.direct_rows, direct);
            rows.push({ kind: "subtotal", label: _t("Gross margin (GM1)"), amount: v.gm1, uid: "t-gm1" });
            if ((v.charge_rule_rows || []).length || v.charges) {
                rows.push({ kind: "section", label: charges, amount: v.charges, uid: "s-charges" });
                push(v.charge_rule_rows || [], charges);
            }
            push(entity.bench_rows, _t("Bench"));
            push(entity.overhead_rows, _t("Other costs"));
            rows.push({ kind: "subtotal", label: _t("Unit result"), amount: v.unit_result, uid: "t-unit" });
            return rows;
        }
        push(entity.direct_rows, _t("Direct"));
        push(entity.overhead_rows, _t("Overhead"));
        push(entity.bench_rows, _t("Bench"));
        push(v.charge_rule_rows || [], _t("Internal charges"));
        return rows;
    }

    openSuspense() {
        this.actionService.doAction("tnq_finance.tnq_finance_suspense_action");
    }

    async drilldown(entity) {
        const action = await this.orm.call("tnq.finance.report", "action_open_entity_lines", [
            this.scope,
            entity.id,
            this.state.month,
        ]);
        this.actionService.doAction(action);
    }

    print() {
        const periodId = this.state.data.period_id;
        if (!periodId) {
            return;
        }
        this.actionService.doAction("tnq_finance.action_report_pnl_monthly", {
            additionalContext: { active_ids: [periodId], active_id: periodId, active_model: "tnq.finance.period" },
        });
    }
}

registry.category("actions").add("tnq_finance.pnl_report", OptFinancePnlReport);
