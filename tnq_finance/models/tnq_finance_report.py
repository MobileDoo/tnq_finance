"""Viewer-aware P&L reporting (the only way leaders and managers read finance figures).

Leaders and managers have no ORM access to ``tnq.finance.pnl.line``. This service reads the
snapshot as superuser, and only after:

* restricting periods to *published* ones (executives also see *computed* periods);
* restricting lines to the viewer's scope (``res.users._tnq_scope_projects`` /
  ``_tnq_managed_departments``; company scope is executive-only);
* transforming the cost buckets by the viewer's visibility (see ``_tnq_present``):

  ===========  =================================================================
  detail       one row per bucket, with its sources (labels) and hours
  amount       one row per bucket, total only
  lump         merged into the "Other operating costs" row
  hidden       no row; still counted in the overhead total and GM2
  ===========  =================================================================

  The labor cost variance (real payroll - standard labor) is executive-only. Small teams
  (fewer people than the company's minimum team size) get direct labor and other direct costs
  merged into one "Direct costs" row without hours, and their bench merged into overhead; a
  total row containing a guarded entity is guarded too (no inference by subtraction).

GM1 and GM2 are always computed on the full amounts, so the margins every level sees are the
same truthful numbers; only the breakdown differs.

Finance modes (``hr.department._tnq_finance_effective_mode``):

* departments in *managed* mode and their projects are invisible to non-executives in every API
  (``_tnq_scope_entities``); projects without department are not affected;
* autonomous departments see their revenue by category and their internal charges per rule;
  GM2 (= unit result) = GM1 - overhead - bench - internal charges;
* pending (unconfirmed / rejected) internal amounts are reported as ``pending_in`` / ``pending_out``
  and never counted;
* the company scope eliminates every ``internal`` line (internal sales, internal purchases,
  charges and fee income), so the company net is the same with or without them;
* executives get a ``'shared'`` pseudo-entity in the department scope (shared services):
  company-level fee income and costs (not the labor variance, not unassigned customer revenue).
"""
from collections import defaultdict
from datetime import date

from dateutil.relativedelta import relativedelta

from odoo import api, fields, models
from odoo.exceptions import AccessError
from odoo.tools.misc import format_date

from .tnq_finance_bucket import stricter

FINANCE_LEVELS = ('executive', 'manager', 'leader')


def _pct(part, whole):
    return round(part / whole * 100.0, 2) if whole else 0.0


class OptFinanceReport(models.AbstractModel):
    _name = 'tnq.finance.report'
    _description = 'Viewer-aware P&L report service'

    # ------------------------------------------------------------------
    # Viewer context
    # ------------------------------------------------------------------
    @api.model
    def _tnq_level(self):
        if self.env.su:
            return 'executive'
        return self.env.user._tnq_access_level()

    @api.model
    def _tnq_check_level(self):
        level = self._tnq_level()
        if level not in FINANCE_LEVELS:
            raise AccessError(self.env._("Finance reports are available to leaders, managers and executives."))
        return level

    @api.model
    def _tnq_periods(self, level, date_from=None, date_to=None, company_ids=None):
        states = ['computed', 'published'] if level == 'executive' else ['published']
        domain = [('state', 'in', states),
                  ('company_id', 'in', company_ids or self.env.company.ids)]
        if date_from:
            domain.append(('month', '>=', fields.Date.to_date(date_from).replace(day=1)))
        if date_to:
            domain.append(('month', '<=', fields.Date.to_date(date_to)))
        return self.env['tnq.finance.period'].sudo().search(domain, order='month')

    @api.model
    def _tnq_is_managed(self, departments):
        """Ids of the given departments whose effective finance mode is managed."""
        return {d.id for d in departments.sudo().with_context(active_test=False)
                if d._tnq_finance_effective_mode() == 'managed'}

    @api.model
    def _tnq_scope_entities(self, scope, level):
        """Allowed entity ids for the scope, or None for 'everything' (executive).

        Non-executives never see managed departments nor the projects of managed departments.
        """
        user = self.env.user
        if level == 'executive':
            return None
        if scope == 'project':
            projects = user._tnq_scope_projects(level)
            managed = self._tnq_is_managed(projects.department_id)
            return {p.id for p in projects if p.department_id.id not in managed}
        if scope == 'department' and level == 'manager':
            departments = user._tnq_managed_departments()
            return set(departments.ids) - self._tnq_is_managed(departments)
        return set()

    @api.model
    def _tnq_line_domain(self, scope, level, periods, entity_ids=None):
        """Domain on pnl lines for the scope, filtered by the viewer's allowed entities."""
        allowed = self._tnq_scope_entities(scope, level)
        if entity_ids is not None:
            entity_ids = set(entity_ids)
            allowed = entity_ids if allowed is None else allowed & entity_ids
        domain = [('period_id', 'in', periods.ids)]
        if scope == 'project':
            if allowed is None:
                domain.append(('project_id', '!=', False))
            else:
                domain.append(('project_id', 'in', list(allowed)))
        elif scope == 'department':
            if allowed is not None:
                domain.append(('department_id', 'in', list(allowed)))
        elif scope == 'company':
            if level != 'executive':
                return [('id', '=', 0)]
            if allowed is not None:
                domain.append(('company_id', 'in', list(allowed)))
        return domain

    # ------------------------------------------------------------------
    # Aggregation
    # ------------------------------------------------------------------
    @api.model
    def _tnq_new_agg(self):
        return {
            'revenue': 0.0, 'buckets': defaultdict(lambda: {'amount': 0.0, 'hours': 0.0,
                                                            'details': defaultdict(float),
                                                            'leader_vis': None, 'manager_vis': None}),
            'headcount': defaultdict(int), 'hours': 0.0, 'revenue_details': defaultdict(float),
            'revenue_by_category': defaultdict(float), 'internal_revenue': 0.0,
            # {bucket_id: {rule name: {line label (with basis): amount}}}
            'charges': defaultdict(lambda: defaultdict(lambda: defaultdict(float))),
            'pending_in': 0.0, 'pending_out': 0.0,
        }

    @api.model
    def _tnq_line_key(self, scope, line, shared=False):
        """Entity key of a snapshot line (``'shared'``: shared services, see module doc)."""
        if scope == 'project':
            return line['project_id'] and line['project_id'][0]
        if scope == 'department':
            if line['department_id']:
                return line['department_id'][0]
            if shared and not line['project_id'] and (
                    (line['line_type'] == 'cost' and line.get('bucket_kind') != 'labor_variance')
                    or (line['line_type'] == 'revenue' and line.get('internal'))):
                return 'shared'
            return False
        return line['company_id'][0]

    @api.model
    def _tnq_category_label(self, line):
        if line.get('revenue_category_id'):
            return line['revenue_category_id'][1]
        if line.get('source') == 'charge':
            return self.env._("Internal charges income")
        return self.env._("Other revenue")

    @api.model
    def _tnq_aggregate(self, scope, lines, shared=False):
        """Group snapshot lines by entity: {key: agg}. Info lines provide headcount.

        :param shared: department scope only, group company-level lines into the ``'shared'`` entity
        """
        aggs = {}

        def agg_for(key):
            if key not in aggs:
                aggs[key] = self._tnq_new_agg()
            return aggs[key]

        for line in lines:
            if scope == 'company' and line.get('internal'):
                continue  # internal pairs, charges and fee income are eliminated at company level
            key = self._tnq_line_key(scope, line, shared=shared)
            if line.get('pending'):
                # suspense items are displayed but never counted
                if line['line_type'] == 'revenue':
                    agg_for(key)['pending_in'] += line['amount']
                elif line['line_type'] == 'cost':
                    agg_for(key)['pending_out'] += line['amount']
                continue
            period = line['period_id'][0]
            agg = agg_for(key)
            if line['line_type'] == 'info':
                # headcount of the entity itself only (not of sub-entities)
                is_own = (
                    (scope == 'project') or
                    (scope == 'department' and not line['project_id']) or
                    (scope == 'company' and not line['project_id'] and not line['department_id'])
                )
                if is_own:
                    agg['headcount'][period] += line['headcount']
                continue
            if line['line_type'] == 'revenue':
                agg['revenue'] += line['amount']
                agg['revenue_details'][line['label'] or ''] += line['amount']
                agg['revenue_by_category'][self._tnq_category_label(line)] += line['amount']
                if line.get('internal'):
                    agg['internal_revenue'] += line['amount']
                continue
            if line.get('bucket_kind') == 'internal_charge':
                label = line['label'] or ''
                rule = line['charge_rule_id'][1] if line.get('charge_rule_id') else label
                agg['charges'][line['bucket_id'][0]][rule][label] += line['amount']
            bucket = agg['buckets'][line['bucket_id'][0]]
            bucket['amount'] += line['amount']
            bucket['hours'] += line['hours']
            label = line['label'] or ''
            if line['allocated']:
                label = self.env._("%s (allocated)", label)
            bucket['details'][label] += line['amount']
            bucket['leader_vis'] = stricter(bucket['leader_vis'], line['leader_visibility'])
            bucket['manager_vis'] = stricter(bucket['manager_vis'], line['manager_visibility'])
        return aggs

    @api.model
    def _tnq_fetch(self, domain):
        return self.env['tnq.finance.pnl.line'].sudo().search_read(domain, [
            'period_id', 'company_id', 'department_id', 'project_id', 'bucket_id', 'line_type', 'amount',
            'hours', 'headcount', 'label', 'allocated', 'leader_visibility', 'manager_visibility', 'pending',
            'internal', 'revenue_category_id', 'charge_rule_id', 'bucket_kind', 'source'])

    @api.model
    def _tnq_headcount(self, agg):
        counts = agg['headcount']
        return round(sum(counts.values()) / len(counts), 2) if counts else 0.0

    @api.model
    def _tnq_min_team(self):
        return self.env.company.tnq_finance_min_team_size or 0

    # ------------------------------------------------------------------
    # Visibility transformation
    # ------------------------------------------------------------------
    @api.model
    def _tnq_present(self, agg, level, guarded=None):
        """Turn an entity aggregate into viewer-safe values and rows."""
        Bucket = self.env['tnq.finance.cost.bucket'].sudo().with_context(active_test=False)
        buckets = Bucket.browse(list(agg['buckets'])).sorted(lambda b: (b.sequence, b.id))
        executive = level == 'executive'
        headcount = self._tnq_headcount(agg)
        if guarded is None:
            guarded = (not executive and headcount < self._tnq_min_team()
                       and any(b.kind == 'direct_labor' for b in buckets))
        lump_bucket = Bucket.search([('kind', '=', 'overhead'), ('is_default', '=', True),
                                     ('company_id', 'in', [self.env.company.id, False])], limit=1)
        lump_label = lump_bucket.name or self.env._("Other operating costs")

        revenue = agg['revenue']
        totals = defaultdict(float)
        direct_rows, overhead_rows, bench_rows, charge_rows = [], [], [], []
        lump_total, hidden_total, lump_used = 0.0, 0.0, False
        charge_lump = 0.0
        # values['charge_rule_rows']: one row per rule when every visible charge bucket is 'detail',
        # else one "Internal charges" row; hidden buckets are left out (counted, has_hidden)
        rule_rows, rule_detail, charge_visible = [], True, 0.0
        own_lump_row = None
        labor_hours = 0.0
        for bucket in buckets:
            data = agg['buckets'][bucket.id]
            amount = data['amount']
            kind = 'direct_other' if bucket.kind == 'internal_purchase' else bucket.kind
            totals[kind] += amount
            if bucket.kind == 'direct_labor':
                labor_hours += data['hours']
            if executive:
                vis = 'detail'
            else:
                snapshot = data['leader_vis'] if level == 'leader' else data['manager_vis']
                vis = stricter(snapshot, bucket._visibility_for(level))
            row = {'key': bucket.code, 'label': bucket.name, 'amount': amount}
            if vis == 'detail':
                row['details'] = [{'label': k, 'amount': v} for k, v in sorted(data['details'].items()) if v]
                if bucket.kind in ('direct_labor', 'bench'):
                    row['hours'] = round(data['hours'], 2)
            if bucket.kind == 'internal_charge':
                # own block (spec 4.4): never mixed into overhead rows or the lump
                if vis != 'hidden':
                    charge_visible += amount
                if vis == 'detail':
                    for rule, labels in sorted(agg['charges'][bucket.id].items()):
                        # basis text ("HR: 4 × 1,000") only when the rule has a single line label
                        label = next(iter(labels)) if len(labels) == 1 else rule
                        if sum(labels.values()):
                            rule_rows.append({'label': label, 'amount': sum(labels.values())})
                elif vis != 'hidden':
                    rule_detail = False
                if vis == 'lump':
                    charge_lump += amount
                elif vis == 'hidden':
                    hidden_total += amount
                else:
                    charge_rows.append(row)
                continue
            if kind in ('direct_labor', 'direct_other'):
                if not guarded:
                    if vis in ('lump', 'hidden'):  # not allowed by constraint; be safe
                        row.pop('details', None)
                    direct_rows.append(row)
            elif bucket.kind == 'labor_variance':
                continue  # handled below, executive-only
            elif bucket.kind == 'bench' and vis in ('detail', 'amount') and not guarded:
                bench_rows.append(row)
            else:
                # overhead (or bench lumped / hidden / guarded)
                if bucket.kind == 'bench' and vis in ('detail', 'amount'):
                    vis = 'lump'  # guarded small team: bench merged into overhead
                if vis == 'lump':
                    lump_total += amount
                    lump_used = True
                elif vis == 'hidden':
                    hidden_total += amount
                else:
                    if bucket == lump_bucket:
                        own_lump_row = row
                    overhead_rows.append(row)
        if lump_used:
            if own_lump_row is not None:
                own_lump_row['amount'] += lump_total
                own_lump_row.pop('details', None)
                own_lump_row['key'] = 'lump'
            elif lump_total:
                overhead_rows.append({'key': 'lump', 'label': lump_label, 'amount': lump_total})
        if charge_lump:
            charge_rows.append({'key': 'charges', 'label': self.env._("Internal charges"), 'amount': charge_lump})
        if not rule_detail:
            rule_rows = [{'label': self.env._("Internal charges"), 'amount': charge_visible}] \
                if charge_visible else []
        if guarded:
            direct_rows = [{'key': 'direct', 'label': self.env._("Direct costs"),
                            'amount': totals['direct_labor'] + totals['direct_other']}]

        direct_total = totals['direct_labor'] + totals['direct_other']
        gm1 = revenue - direct_total
        overhead_all = totals['overhead']
        bench_all = totals['bench']
        # internal charges (autonomous units) reduce GM2; their company-level fee income offsets them
        gm2 = gm1 - overhead_all - bench_all - totals['internal_charge']
        bench_shown = bool(bench_rows)
        values = {
            'revenue': revenue,
            'direct_labor': None if guarded else totals['direct_labor'],
            'direct_other': None if guarded else totals['direct_other'],
            'direct_total': direct_total,
            'gm1': gm1, 'gm1_pct': _pct(gm1, revenue),
            'overhead': overhead_all + (0.0 if bench_shown else bench_all),
            'bench': bench_all if bench_shown else None,
            'charges': totals['internal_charge'],
            'charge_rule_rows': rule_rows,
            'revenue_by_category': [{'label': k, 'amount': v}
                                    for k, v in sorted(agg['revenue_by_category'].items()) if v],
            'internal_revenue': agg['internal_revenue'],
            'pending_in': agg['pending_in'], 'pending_out': agg['pending_out'],
            'unit_result': gm2,
            'gm2': gm2, 'gm2_pct': _pct(gm2, revenue),
            'hours': None if guarded else round(labor_hours, 2),
            'headcount': headcount,
            'revenue_per_head': round(revenue / headcount, 2) if headcount else 0.0,
            'has_hidden': bool(hidden_total) and not executive,
        }
        if executive:
            variance = totals['labor_variance']
            values.update({'labor_variance': variance, 'net': gm2 - variance, 'net_pct': _pct(gm2 - variance, revenue)})
        return {
            'values': values, 'guarded': guarded, 'direct_rows': direct_rows,
            'overhead_rows': overhead_rows, 'bench_rows': bench_rows, 'charge_rows': charge_rows,
        }

    @api.model
    def _tnq_merge_aggs(self, aggs):
        merged = self._tnq_new_agg()
        for agg in aggs:
            merged['revenue'] += agg['revenue']
            for key in ('internal_revenue', 'pending_in', 'pending_out'):
                merged[key] += agg[key]
            for label, amount in agg['revenue_by_category'].items():
                merged['revenue_by_category'][label] += amount
            for bucket_id, rules in agg['charges'].items():
                for rule, labels in rules.items():
                    # several entities: one row per rule, the basis text is entity-specific
                    merged['charges'][bucket_id][rule][rule] += sum(labels.values())
            for period, count in agg['headcount'].items():
                merged['headcount'][period] += count
            for bucket_id, data in agg['buckets'].items():
                target = merged['buckets'][bucket_id]
                target['amount'] += data['amount']
                target['hours'] += data['hours']
                for label, amount in data['details'].items():
                    target['details'][label] += amount
                target['leader_vis'] = stricter(target['leader_vis'], data['leader_vis'])
                target['manager_vis'] = stricter(target['manager_vis'], data['manager_vis'])
        return merged

    # ------------------------------------------------------------------
    # Public RPC API (used by the OWL report and the PDF)
    # ------------------------------------------------------------------
    @api.model
    def get_available_months(self):
        level = self._tnq_check_level()
        periods = self._tnq_periods(level)
        return [{'month': fields.Date.to_string(p.month), 'name': p.name, 'state': p.state, 'period_id': p.id,
                 'partial': p.is_partial}
                for p in periods.sorted('month', reverse=True)]

    @api.model
    def get_pnl_report(self, scope='project', month=None, entity_ids=None):
        """Viewer-specific P&L for one month, with the previous month for comparison.

        :param scope: 'project' | 'department' | 'company'
        :param month: ISO date in the month (default: latest visible period)
        :param entity_ids: optional subset of project / department ids (always intersected with scope)
        """
        level = self._tnq_check_level()
        if scope not in ('project', 'department', 'company'):
            raise AccessError(self.env._("Unknown report scope."))
        if scope == 'company' and level != 'executive':
            raise AccessError(self.env._("The company P&L is reserved to executives."))
        months = self.get_available_months()
        currency = self.env.company.currency_id
        result = {
            'level': level, 'scope': scope, 'months': months, 'month': False, 'month_name': '',
            'previous_name': '', 'entities': [], 'total': False, 'can_drilldown': level == 'executive',
            'min_team': self._tnq_min_team(),
            'currency': {'symbol': currency.symbol, 'position': currency.position,
                         'digits': currency.decimal_places},
            'lump_label': self.env._("Other operating costs"),
        }
        if not months:
            return result
        target = fields.Date.to_date(month).replace(day=1) if month else fields.Date.to_date(months[0]['month'])
        period = self._tnq_periods(level, target, target)
        if not period:
            return result
        previous = self._tnq_periods(level, target - relativedelta(months=1), target - relativedelta(months=1))
        result.update({'month': fields.Date.to_string(target), 'month_name': period[0].name,
                       'previous_name': previous[:1].name or '', 'period_id': period[0].id,
                       'partial_as_of': format_date(self.env, period[0].as_of) if period[0].is_partial else ''})

        shared = scope == 'department' and level == 'executive'
        current = self._tnq_aggregate(scope, self._tnq_fetch(self._tnq_line_domain(scope, level, period, entity_ids)),
                                      shared=shared)
        prev = self._tnq_aggregate(scope, self._tnq_fetch(self._tnq_line_domain(scope, level, previous, entity_ids)),
                                   shared=shared) if previous else {}
        names = self._tnq_entity_names(scope, set(current) | set(prev))
        autonomous = self._tnq_autonomous_keys(scope, set(current))
        entities = []
        for key, agg in current.items():
            entity = self._tnq_present(agg, level)
            entity.update({'id': key or 0, 'name': names.get(key, ''), 'autonomous': key in autonomous})
            entity['previous'] = self._tnq_present(prev[key], level)['values'] if key in prev else False
            self._tnq_attach_previous_rows(entity, self._tnq_present(prev[key], level) if key in prev else None)
            entities.append(entity)
        entities.sort(key=lambda e: (-e['values']['revenue'], e['name']))
        result['entities'] = entities
        if entities:
            any_guarded = any(e['guarded'] for e in entities)
            total = self._tnq_present(self._tnq_merge_aggs(current.values()), level, guarded=any_guarded or None)
            total_prev = self._tnq_present(self._tnq_merge_aggs(prev.values()), level, guarded=any_guarded or None) \
                if prev else None
            total['previous'] = total_prev['values'] if total_prev else False
            self._tnq_attach_previous_rows(total, total_prev)
            # unit layout ("Unit result") for the total only when every entity of the view is autonomous
            total.update({'id': 0, 'name': self.env._("Total"),
                          'autonomous': all(e['autonomous'] for e in entities)})
            result['total'] = total
            if shared:
                result['total_note'] = self.env._(
                    "The Total adds up the departments gross: it includes internal revenue (internal sales and "
                    "support between units) and the fee income of internal charges (Shared services), which the "
                    "company P&L eliminates.")
        return result

    @api.model
    def _tnq_attach_previous_rows(self, entity, previous):
        prev_rows = {}
        if previous:
            for section in ('direct_rows', 'overhead_rows', 'bench_rows', 'charge_rows'):
                for row in previous[section]:
                    prev_rows[row['key']] = row['amount']
        for section in ('direct_rows', 'overhead_rows', 'bench_rows', 'charge_rows'):
            for row in entity[section]:
                row['previous'] = prev_rows.get(row['key'])

    @api.model
    def _tnq_autonomous_keys(self, scope, keys):
        """Entity keys (departments, or projects of departments) in autonomous finance mode."""
        ids = [k for k in keys if k and k != 'shared']
        if scope == 'project':
            projects = self.env['project.project'].sudo().with_context(active_test=False).browse(ids).exists()
            departments = projects.department_id
            auto = {d.id for d in departments if d._tnq_finance_effective_mode() == 'autonomous'}
            return {p.id for p in projects if p.department_id.id in auto}
        if scope == 'department':
            departments = self.env['hr.department'].sudo().with_context(active_test=False).browse(ids).exists()
            return {d.id for d in departments if d._tnq_finance_effective_mode() == 'autonomous'}
        return set()

    @api.model
    def _tnq_entity_names(self, scope, keys):
        ids = [k for k in keys if k and k != 'shared']
        if scope == 'project':
            records = self.env['project.project'].sudo().with_context(active_test=False).browse(ids)
        elif scope == 'department':
            records = self.env['hr.department'].sudo().with_context(active_test=False).browse(ids)
        else:
            records = self.env['res.company'].sudo().browse(ids)
        names = {r.id: r.display_name for r in records.exists()}
        names[False] = self.env._("No delivery unit") if scope == 'department' else self.env._("Unassigned")
        if scope == 'department':
            names['shared'] = self.env._("Shared services")
        return names

    @api.model
    def action_open_entity_lines(self, scope, entity_id, month):
        """Executive drill-down: snapshot lines of an entity for a month."""
        if self._tnq_level() != 'executive':
            raise AccessError(self.env._("Only executives can drill down to source entries."))
        target = fields.Date.to_date(month).replace(day=1)
        domain = [('date', '=', target), ('line_type', '!=', 'info')]
        if scope == 'department' and entity_id == 'shared':
            domain += [('department_id', '=', False), ('project_id', '=', False),
                       ('bucket_kind', 'not in', ['labor_variance']),
                       '|', ('line_type', '=', 'cost'), ('internal', '=', True)]
        elif scope == 'project':
            domain.append(('project_id', '=', entity_id or False))
        elif scope == 'department' and entity_id:
            domain.append(('department_id', '=', entity_id))
        elif scope == 'department':
            # "No delivery unit": company-level lines that are not part of the shared services entity
            domain += [('department_id', '=', False),
                       '|', '|', ('project_id', '!=', False), ('bucket_kind', '=', 'labor_variance'),
                       '&', ('line_type', '!=', 'cost'), ('internal', '=', False)]
        action = self.env['ir.actions.act_window']._for_xml_id('tnq_finance.tnq_finance_pnl_line_action')
        action.update({'domain': domain, 'context': {'search_default_g_bucket': 1}})
        return action

    # ------------------------------------------------------------------
    # Figures API (see tnq.finance.pnl.line._tnq_finance_figures)
    # ------------------------------------------------------------------
    @api.model
    def _tnq_figures(self, scope, record_ids, date_from, date_to):
        level = self._tnq_level()
        empty = {'revenue': 0.0, 'direct_cost': 0.0, 'gm1': 0.0, 'gm1_pct': 0.0, 'overhead': 0.0, 'charges': 0.0,
                 'internal_revenue': 0.0, 'unit_result': 0.0, 'gm2': 0.0, 'gm2_pct': 0.0, 'headcount': 0.0, 'revenue_per_head': 0.0, 'months': 0,
                 'currency_id': self.env.company.currency_id.id}
        if level not in FINANCE_LEVELS:
            return empty
        company_ids = record_ids if scope == 'company' else None
        periods = self._tnq_periods(level, date_from, date_to, company_ids=company_ids or self.env.companies.ids)
        if not periods:
            return empty
        domain = self._tnq_line_domain(scope, level, periods, record_ids or None)
        aggs = self._tnq_aggregate(scope, self._tnq_fetch(domain))
        if not aggs:
            return dict(empty, months=len(periods))
        merged = self._tnq_merge_aggs(aggs.values())
        revenue = merged['revenue']
        kinds = defaultdict(float)
        Bucket = self.env['tnq.finance.cost.bucket'].sudo().with_context(active_test=False)
        for bucket_id, data in merged['buckets'].items():
            kind = Bucket.browse(bucket_id).kind
            kinds['direct_other' if kind == 'internal_purchase' else kind] += data['amount']
        direct = kinds['direct_labor'] + kinds['direct_other']
        gm1 = revenue - direct
        overhead = kinds['overhead'] + kinds['bench']
        charges = kinds['internal_charge']
        gm2 = gm1 - overhead - charges
        headcount = self._tnq_headcount(merged)
        return {
            'revenue': revenue, 'direct_cost': direct, 'gm1': gm1, 'gm1_pct': _pct(gm1, revenue),
            'overhead': overhead, 'charges': charges, 'internal_revenue': merged['internal_revenue'],
            'unit_result': gm2, 'gm2': gm2, 'gm2_pct': _pct(gm2, revenue), 'headcount': headcount,
            'revenue_per_head': round(revenue / headcount, 2) if headcount else 0.0, 'months': len(periods),
            'currency_id': periods[0].company_id.currency_id.id,
        }

    # ------------------------------------------------------------------
    # Dashboard providers (tnq.dashboard.source, category Finance)
    # ------------------------------------------------------------------
    @api.model
    def _tnq_dash_scope(self, level):
        """Natural scope of the viewer for dashboards: executive company, manager departments, leader projects."""
        return {'executive': 'company', 'manager': 'department', 'leader': 'project'}[level]

    @api.model
    def _tnq_dash_range(self, params, default_months=6):
        """Date range from params; without dates, the months ending with the latest visible period."""
        if params.get('date_to'):
            date_to = fields.Date.to_date(params['date_to'])
        else:
            latest = self._tnq_periods(self._tnq_level())[-1:]
            date_to = latest.date_to if latest else fields.Date.context_today(self)
        if params.get('date_from'):
            date_from = fields.Date.to_date(params['date_from'])
        else:
            date_from = (date_to.replace(day=1) - relativedelta(months=default_months - 1))
        return date_from, date_to

    @api.model
    def _tnq_dash_lines(self, level, periods, params, scope=None):
        scope = scope or self._tnq_dash_scope(level)
        dept_ids = None
        if params.get('department_id'):
            dept_ids = self.env['hr.department'].sudo().with_context(active_test=False).search(
                [('id', 'child_of', int(params['department_id']))]).ids
            if scope == 'company':
                # company-level statistics (headcount) cannot be split by department:
                # aggregate the filtered departments instead
                scope = 'department'
        entity_ids = None
        if scope == 'project' and params.get('project_id'):
            entity_ids = [int(params['project_id'])]
        elif scope == 'department' and dept_ids is not None:
            entity_ids = dept_ids
        domain = self._tnq_line_domain(scope, level, periods, entity_ids)
        if scope == 'project' and dept_ids is not None:
            domain.append(('department_id', 'in', dept_ids))
        if scope != 'project' and params.get('project_id'):
            domain.append(('project_id', '=', int(params['project_id'])))
        return scope, self._tnq_fetch(domain)

    @api.model
    def _tnq_dash_revenue_by_month(self, params):
        level = self._tnq_check_level()
        date_from, date_to = self._tnq_dash_range(params)
        periods = self._tnq_periods(level, date_from, date_to)
        labels, revenue, gm2 = [], [], []
        for period in periods:
            scope, lines = self._tnq_dash_lines(level, period, params)
            aggs = self._tnq_aggregate(scope, lines)
            merged = self._tnq_merge_aggs(aggs.values())
            values = self._tnq_present(merged, level)['values']
            labels.append(period.name)
            revenue.append(values['revenue'])
            gm2.append(values['gm2'])
        return {
            'type': 'chart', 'chart': 'bar', 'labels': labels, 'format': 'currency',
            'currency_id': self.env.company.currency_id.id,
            'datasets': [{'label': self.env._("Revenue"), 'data': revenue},
                         {'label': self.env._("GM2"), 'data': gm2}],
        }

    @api.model
    def _tnq_dash_project_values(self, params, default_months=1):
        level = self._tnq_check_level()
        date_from, date_to = self._tnq_dash_range(params, default_months)
        periods = self._tnq_periods(level, date_from, date_to)
        if not periods:
            return level, []
        _scope, lines = self._tnq_dash_lines(level, periods, params, scope='project')
        aggs = self._tnq_aggregate('project', lines)
        names = self._tnq_entity_names('project', set(aggs))
        rows = []
        for key, agg in aggs.items():
            values = self._tnq_present(agg, level)['values']
            rows.append(dict(values, id=key, name=names.get(key, '')))
        return level, rows

    @api.model
    def _tnq_dash_gm_by_project(self, params):
        _level, rows = self._tnq_dash_project_values(params)
        rows = sorted((r for r in rows if r['revenue']), key=lambda r: r['gm2_pct'])[:int(params.get('limit') or 15)]
        return {
            'type': 'chart', 'chart': 'hbar', 'format': 'percent', 'labels': [r['name'] for r in rows],
            'datasets': [{'label': self.env._("GM1 %"), 'data': [r['gm1_pct'] for r in rows]},
                         {'label': self.env._("GM2 %"), 'data': [r['gm2_pct'] for r in rows]}],
        }

    @api.model
    def _tnq_dash_loss_projects(self, params):
        _level, rows = self._tnq_dash_project_values(params)
        rows = sorted((r for r in rows if r['gm2'] < 0), key=lambda r: r['gm2'])[:int(params.get('limit') or 10)]
        currency_id = self.env.company.currency_id.id
        return {
            'type': 'table',
            'columns': [
                {'key': 'name', 'label': self.env._("Project")},
                {'key': 'revenue', 'label': self.env._("Revenue"), 'format': 'currency'},
                {'key': 'gm1', 'label': self.env._("GM1"), 'format': 'currency'},
                {'key': 'gm2', 'label': self.env._("GM2"), 'format': 'currency'},
                {'key': 'gm2_pct', 'label': self.env._("GM2 %"), 'format': 'percent'},
            ],
            'rows': [{'id': r['id'], 'name': r['name'], 'revenue': r['revenue'], 'gm1': r['gm1'],
                      'gm2': r['gm2'], 'gm2_pct': r['gm2_pct']} for r in rows],
            'currency_id': currency_id,
        }

    @api.model
    def _tnq_dash_cost_structure(self, params):
        level = self._tnq_check_level()
        date_from, date_to = self._tnq_dash_range(params, 1)
        periods = self._tnq_periods(level, date_from, date_to)
        labels, data = [], []
        if periods:
            scope, lines = self._tnq_dash_lines(level, periods, params)
            aggs = self._tnq_aggregate(scope, lines)
            presented = [self._tnq_present(agg, level) for agg in aggs.values()]
            any_guarded = any(p['guarded'] for p in presented)
            merged = self._tnq_present(self._tnq_merge_aggs(aggs.values()), level, guarded=any_guarded or None)
            sums = defaultdict(float)
            order = []
            for section in ('direct_rows', 'bench_rows', 'overhead_rows'):
                for row in merged[section]:
                    if row['label'] not in sums:
                        order.append(row['label'])
                    sums[row['label']] += row['amount']
            charges = sum(row['amount'] for row in merged['values']['charge_rule_rows'])
            if charges:
                label = self.env._("Internal charges")
                order.append(label)
                sums[label] += charges
            if level == 'executive' and merged['values'].get('labor_variance'):
                label = self.env._("Labor cost variance")
                order.append(label)
                sums[label] += merged['values']['labor_variance']
            for label in order:
                if sums[label] > 0:
                    labels.append(label)
                    data.append(round(sums[label], 2))
        return {'type': 'chart', 'chart': 'doughnut', 'format': 'currency', 'labels': labels,
                'currency_id': self.env.company.currency_id.id,
                'datasets': [{'label': self.env._("Costs"), 'data': data}],
                'help': self.env._("Costs grouped according to your visibility level; hidden costs are not shown.")}

    @api.model
    def _tnq_dash_merged(self, params, default_months=1):
        """Viewer-safe values of the whole dashboard scope over the range (all entities merged)."""
        level = self._tnq_check_level()
        date_from, date_to = self._tnq_dash_range(params, default_months)
        periods = self._tnq_periods(level, date_from, date_to)
        if not periods:
            return None
        scope, lines = self._tnq_dash_lines(level, periods, params)
        aggs = self._tnq_aggregate(scope, lines)
        if not aggs:
            return None
        return self._tnq_present(self._tnq_merge_aggs(aggs.values()), level)['values']

    @api.model
    def _tnq_dash_revenue_by_category(self, params):
        values = self._tnq_dash_merged(params)
        rows = [r for r in (values or {}).get('revenue_by_category', []) if r['amount'] > 0]
        return {'type': 'chart', 'chart': 'doughnut', 'format': 'currency',
                'currency_id': self.env.company.currency_id.id,
                'labels': [r['label'] for r in rows],
                'datasets': [{'label': self.env._("Revenue"), 'data': [round(r['amount'], 2) for r in rows]}],
                'help': self.env._("Confirmed revenue of your scope by revenue category; "
                                   "internal revenue is eliminated at company level.")}

    @api.model
    def _tnq_dash_charges_by_item(self, params):
        values = self._tnq_dash_merged(params)
        rows = sorted((r for r in (values or {}).get('charge_rule_rows', []) if r['amount']),
                      key=lambda r: -r['amount'])
        return {'type': 'chart', 'chart': 'hbar', 'format': 'currency',
                'currency_id': self.env.company.currency_id.id,
                'labels': [r['label'] for r in rows],
                'datasets': [{'label': self.env._("Internal charges"),
                              'data': [round(r['amount'], 2) for r in rows]}],
                'help': self.env._("Internal charges paid to the company by autonomous departments, per charge. "
                                   "At company scope internal charges are eliminated: use a department filter.")}

    @api.model
    def _tnq_dash_unit_result_by_month(self, params):
        level = self._tnq_check_level()
        date_from, date_to = self._tnq_dash_range(params)
        labels, revenue, charges, result = [], [], [], []
        for period in self._tnq_periods(level, date_from, date_to):
            scope, lines = self._tnq_dash_lines(level, period, params)
            values = self._tnq_present(self._tnq_merge_aggs(self._tnq_aggregate(scope, lines).values()),
                                       level)['values']
            labels.append(period.name)
            revenue.append(round(values['revenue'], 2))
            charges.append(round(sum(r['amount'] for r in values['charge_rule_rows']), 2))
            result.append(round(values['unit_result'], 2))
        return {
            'type': 'chart', 'chart': 'bar', 'labels': labels, 'format': 'currency',
            'currency_id': self.env.company.currency_id.id,
            'datasets': [{'label': self.env._("Revenue"), 'data': revenue},
                         {'label': self.env._("Internal charges"), 'data': charges},
                         {'label': self.env._("Unit result"), 'data': result}],
        }

    @api.model
    def _tnq_dash_pending_items(self, params):
        """Suspense items (waiting for confirmation or rejected) the viewer can access."""
        level = self._tnq_level()
        currency_id = self.env.company.currency_id.id
        columns = [
            {'key': 'name', 'label': self.env._("Entry")},
            {'key': 'seller', 'label': self.env._("Seller")},
            {'key': 'buyer', 'label': self.env._("Buyer")},
            {'key': 'amount', 'label': self.env._("Amount"), 'format': 'currency'},
            {'key': 'days_pending', 'label': self.env._("Days pending"), 'format': 'integer'},
        ]
        rows = []
        if level in ('manager', 'executive'):
            Entry = self.env['tnq.finance.revenue.entry']
            domain = [('state', 'in', ('to_confirm', 'rejected')), ('company_id', 'in', self.env.companies.ids)]
            if level != 'executive':
                domain.append(('tnq_in_my_scope', '=', True))
            entries = Entry.search(domain, order='submitted_on asc, id asc', limit=int(params.get('limit') or 20))
            shared = self.env._("Shared services")
            for entry in entries:
                rows.append({
                    'id': entry.id, 'name': entry.name, 'seller': entry.seller_department_id.name or '',
                    'buyer': entry.buyer_department_id.name or (shared if entry.buyer_kind == 'company' else ''),
                    'amount': entry.amount, 'days_pending': entry.days_pending,
                    'rejected': entry.state == 'rejected',
                })
        result = {'type': 'table', 'columns': columns, 'rows': rows, 'currency_id': currency_id,
                  'res_model': 'tnq.finance.revenue.entry', 'row_class_field': 'rejected',
                  'help': self.env._("Unconfirmed internal amounts: shown in the P&L, never counted. "
                                     "Rejected items in red.")}
        if level in ('manager', 'executive'):
            result['action'] = self.env['ir.actions.act_window']._for_xml_id('tnq_finance.tnq_finance_suspense_action')
        return result

    @api.model
    def _tnq_dash_revenue_per_head(self, params):
        level = self._tnq_check_level()
        date_from, date_to = self._tnq_dash_range(params, 1)
        span = relativedelta(date_to.replace(day=1), date_from.replace(day=1)).months + 1

        def value(periods):
            if not periods:
                return 0.0
            scope, lines = self._tnq_dash_lines(level, periods, params)
            aggs = self._tnq_aggregate(scope, lines)
            merged = self._tnq_merge_aggs(aggs.values())
            return self._tnq_present(merged, level)['values']['revenue_per_head']

        current = value(self._tnq_periods(level, date_from, date_to))
        prev_to = date_from.replace(day=1) - relativedelta(days=1)
        prev_from = prev_to.replace(day=1) - relativedelta(months=span - 1)
        previous = value(self._tnq_periods(level, prev_from, prev_to))
        return {'type': 'number', 'value': current, 'previous': previous, 'format': 'currency',
                'currency_id': self.env.company.currency_id.id,
                'help': self.env._("Revenue divided by the average monthly headcount of your scope.")}
