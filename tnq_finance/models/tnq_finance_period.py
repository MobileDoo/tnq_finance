"""Monthly closing period and the P&L snapshot engine.

``action_compute`` rebuilds ``tnq.finance.pnl.line`` for the month:

1. Revenue: posted customer invoices / credit notes (product lines on income accounts),
   split by the analytic distribution on the project's analytic account (``project.account_id``).
   Optional accrued T&M revenue for unbilled billable hours.
2. Direct labor: billable timesheet hours x standard hourly rate (job/grade), never real salaries.
3. Other direct costs: posted journal items on expense accounts (vendor bills, expenses, misc.)
   distributed to a project analytic account.
4. Overhead: posted journal items on bucket accounts / bucket analytic accounts and expense
   accounts without a project, plus manual costs; allocated company -> departments -> projects.
5. Bench: unbilled capacity (or non-billable timesheets) of delivery staff at standard rate,
   per department, then allocated to that department's projects.
5a. Revenue entries (``tnq.finance.revenue.entry``): manual entries and the internal sales generated
   from cross-department timesheets of autonomous staff. Confirmed: seller revenue + buyer internal
   purchase. Waiting / rejected: the same lines flagged ``pending`` (shown, never counted).
5b. Internal charges (``tnq.finance.charge.rule``) of autonomous units (topmost autonomous department
   and its sub-tree): one cost line per unit and rule, and the company-level fee income (Shared services); both internal.
   Company-level costs are weighted with autonomous departments included, but their parts stay at
   company level (Shared services) instead of being booked to them.
6. Labor cost variance: real payroll (manual / payroll accounts) - standard labor. Company-level,
   executive-only, never allocated.

Open month: computed before the month ends, the snapshot runs up to ``as_of`` (today). Bench capacity
stops at that date and charges with a monthly amount (per head, per level, fixed) are prorated by the days
elapsed, so that mid-month figures are not weighed down by costs of days still to come.
"""
import calendar
from collections import defaultdict
from datetime import datetime, time, timedelta

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.tools.misc import formatLang

EXPENSE_TYPES = ('expense', 'expense_other', 'expense_depreciation', 'expense_direct_cost')
INCOME_TYPES = ('income', 'income_other')


class OptFinancePeriod(models.Model):
    _name = 'tnq.finance.period'
    _description = 'Finance closing period'
    _inherit = ['mail.thread']
    _order = 'month desc, company_id'

    name = fields.Char(compute='_compute_name', store=True)
    month = fields.Date(required=True, default=lambda self: fields.Date.context_today(self).replace(day=1),
                        help="Any day of the month; stored as the first day.")
    date_to = fields.Date(compute='_compute_name', store=True, string='End date')
    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company)
    currency_id = fields.Many2one(related='company_id.currency_id')
    state = fields.Selection([('draft', 'Draft'), ('computed', 'Computed'), ('published', 'Published')],
                             default='draft', required=True, tracking=True, copy=False)
    computed_on = fields.Datetime(readonly=True, copy=False)
    as_of = fields.Date(string='Figures up to', readonly=True, copy=False,
                        help="Cut-off date of the last computation: the last day of the month, or the computation "
                             "day when the month was not over yet.")
    is_partial = fields.Boolean(string='Month not over', compute='_compute_is_partial',
                                help="Computed before the end of the month: provisional figures.")
    computed_by_id = fields.Many2one('res.users', readonly=True, copy=False)
    published_on = fields.Datetime(readonly=True, copy=False, tracking=True)
    published_by_id = fields.Many2one('res.users', readonly=True, copy=False, tracking=True)
    warning_note = fields.Text(readonly=True, copy=False, groups='tnq_base.group_executive')
    line_ids = fields.One2many('tnq.finance.pnl.line', 'period_id', groups='tnq_base.group_executive')
    line_count = fields.Integer(compute='_compute_totals', groups='tnq_base.group_executive')
    total_revenue = fields.Monetary(
        compute='_compute_totals', groups='tnq_base.group_executive',
        help="Sum of every counted revenue line of the period, gross: it includes internal revenue (internal sales "
             "and support between units) and the fee income of internal charges, which the company P&L eliminates.")
    total_cost = fields.Monetary(compute='_compute_totals', groups='tnq_base.group_executive')
    total_result = fields.Monetary(compute='_compute_totals', string='Net result',
                                   groups='tnq_base.group_executive')

    _month_company_uniq = models.Constraint('UNIQUE(month, company_id)', 'There is already a period for this month.')

    @api.depends('month')
    def _compute_name(self):
        for period in self:
            if period.month:
                last = calendar.monthrange(period.month.year, period.month.month)[1]
                period.name = period.month.strftime('%Y-%m')
                period.date_to = period.month.replace(day=last)
            else:
                period.name = False
                period.date_to = False

    @api.depends('as_of', 'date_to')
    def _compute_is_partial(self):
        for period in self:
            period.is_partial = bool(period.as_of and period.date_to and period.as_of < period.date_to)

    def _tnq_cutoff(self):
        """Last day the figures can cover today: the month end, or today for the current month."""
        self.ensure_one()
        today = fields.Date.to_date(self.env.context.get('tnq_finance_today')) or fields.Date.context_today(self)
        return max(min(self.date_to, today), self.month)

    def _tnq_stale_partial(self):
        """Provisional snapshot that later days could complete."""
        self.ensure_one()
        return bool(self.as_of and self.as_of < self._tnq_cutoff())

    @api.depends('line_ids.amount', 'line_ids.line_type', 'line_ids.pending')
    def _compute_totals(self):
        for period in self:
            lines = period.sudo().line_ids.filtered(lambda l: not l.pending)
            revenue = sum(lines.filtered(lambda l: l.line_type == 'revenue').mapped('amount'))
            cost = sum(lines.filtered(lambda l: l.line_type == 'cost').mapped('amount'))
            period.line_count = len(lines)
            period.total_revenue = revenue
            period.total_cost = cost
            period.total_result = revenue - cost

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('month'):
                vals['month'] = fields.Date.to_date(vals['month']).replace(day=1)
        return super().create(vals_list)

    def write(self, vals):
        if vals.get('month'):
            vals['month'] = fields.Date.to_date(vals['month']).replace(day=1)
        return super().write(vals)

    # ------------------------------------------------------------------
    # Workflow
    # ------------------------------------------------------------------
    def _check_executive(self):
        if not (self.env.su or self.env.user.has_group('tnq_base.group_executive')):
            raise AccessError(self.env._("Only executives can compute, publish or reset finance periods."))

    def _tnq_recompute(self):
        """Rebuild the snapshot (superuser) and record who computed it; returns the warnings."""
        self.ensure_one()
        warnings = self.sudo()._tnq_compute_lines()
        self.sudo().write({
            'state': 'computed', 'computed_on': fields.Datetime.now(), 'computed_by_id': self.env.uid,
            'as_of': self._tnq_cutoff(),
            'warning_note': '\n'.join(warnings) or False,
        })
        return warnings

    def _tnq_entries_changed(self):
        """Revenue entries of the month (carried ones included) changed after the last computation."""
        self.ensure_one()
        domain = [('company_id', '=', self.company_id.id), ('month', '=', self.month)]
        if self.computed_on:
            domain.append(('write_date', '>', self.computed_on))
        return bool(self.env['tnq.finance.revenue.entry'].sudo().search_count(domain, limit=1))

    def action_compute(self):
        self._check_executive()
        for period in self:
            if period.state == 'published':
                raise UserError(self.env._("Reset the period %s to draft before recomputing it.", period.name))
            warnings = period._tnq_recompute()
            body = self.env._("P&L computed by %s.", self.env.user.name)
            if warnings:
                body += ' ' + ' '.join(warnings)
            period.message_post(body=body)
        return True

    def action_publish(self):
        self._check_executive()
        for period in self:
            if period.state != 'computed':
                raise UserError(self.env._("Only computed periods can be published."))
            stale_partial = period._tnq_stale_partial()
            if period._tnq_entries_changed() or stale_partial:
                # confirmations / adjustments, or days added to a provisional snapshot: never publish stale figures
                warnings = period._tnq_recompute()
                if stale_partial:
                    body = self.env._("The snapshot stopped before the data available today: P&L recomputed by %s "
                                      "before publishing.", self.env.user.name)
                else:
                    body = self.env._("Revenue entries changed since the last computation: P&L recomputed by %s "
                                      "before publishing.", self.env.user.name)
                if warnings:
                    body += ' ' + ' '.join(warnings)
                period.message_post(body=body)
            if period.is_partial:
                period.message_post(body=self.env._(
                    "Published before the end of the month: figures up to %s are provisional; reset and publish "
                    "again after the month end.", period.as_of.strftime('%Y-%m-%d')))
            period.sudo().write({'state': 'published', 'published_on': fields.Datetime.now(),
                                 'published_by_id': self.env.uid})
            period.message_post(body=self.env._("Period published by %s: leaders and managers can now see it.",
                                                self.env.user.name))
            pending = self.env['tnq.finance.revenue.entry'].sudo().search([
                ('company_id', '=', period.company_id.id), ('month', '=', period.month),
                ('state', 'in', ('to_confirm', 'rejected'))], order='id')
            if pending:
                warning = self.env._(
                    "Published with %(count)s suspense items (not counted): %(items)s.", count=len(pending),
                    items='; '.join(f"{e.name} ({e.seller_department_id.name}, "
                                    f"{formatLang(self.env, e.amount, currency_obj=e.currency_id)})"
                                    for e in pending))
                note = period.sudo().warning_note
                period.sudo().warning_note = f"{note}\n{warning}" if note else warning
                period.message_post(body=warning)
        return True

    def action_reset_draft(self):
        self._check_executive()
        for period in self:
            was_published = period.state == 'published'
            period.sudo().write({'state': 'draft'})
            if was_published:
                period.message_post(body=self.env._(
                    "Published period reset to draft by %s (hidden from leaders and managers until republished).",
                    self.env.user.name))
            else:
                period.message_post(body=self.env._("Period reset to draft by %s.", self.env.user.name))
        return True

    def action_view_lines(self):
        self.ensure_one()
        self._check_executive()
        action = self.env['ir.actions.act_window']._for_xml_id('tnq_finance.tnq_finance_pnl_line_action')
        action['domain'] = [('period_id', '=', self.id)]
        action['context'] = {'search_default_g_bucket': 1}
        return action

    def action_open_report(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.client',
            'tag': 'tnq_finance.pnl_report',
            'name': self.env._("P&L %s", self.name),
            'context': {'tnq_scope': 'project', 'tnq_month': fields.Date.to_string(self.month)},
        }

    # ------------------------------------------------------------------
    # Engine
    # ------------------------------------------------------------------
    def _tnq_compute_lines(self):
        """Rebuild the snapshot lines. Runs as superuser; returns a list of warnings."""
        self.ensure_one()
        builder = _PnlBuilder(self)
        items, warnings = builder.build()
        self.line_ids.unlink()
        self.env['tnq.finance.pnl.line'].create(builder.to_line_vals(items))
        return warnings


class _PnlBuilder:
    """Stateful helper computing the P&L items of one period (superuser env)."""

    def __init__(self, period):
        self.period = period
        self.env = period.env
        self.company = period.company_id
        self.currency = self.company.currency_id
        self.date_from = period.month
        self.date_to = period.date_to
        # open month: figures up to today; monthly amounts (charges) prorated by the days elapsed
        self.cutoff = period._tnq_cutoff()
        self.days_elapsed = (self.cutoff - self.date_from).days + 1
        self.days_in_month = self.date_to.day
        Bucket = self.env['tnq.finance.cost.bucket']
        self.buckets = Bucket._tnq_buckets_for(self.company)

        def first(kind, default_only=False):
            found = self.buckets.filtered(lambda b: b.kind == kind and (b.is_default or not default_only))
            return found[:1]

        self.b_labor = first('direct_labor')
        self.b_bench = first('bench')
        self.b_variance = first('labor_variance')
        self.b_direct_default = first('direct_other', True) or first('direct_other')
        self.b_overhead_default = first('overhead', True) or first('overhead')
        self.b_internal_purchase = first('internal_purchase', True) or first('internal_purchase')
        self.items = []
        self.warnings = []
        # statistics used as allocation bases
        self.hours_by_project = defaultdict(float)
        self.people_by_project = defaultdict(set)
        self.revenue_by_project = defaultdict(float)
        self.billable_hours_by_employee = defaultdict(float)
        self.standard_labor_total = 0.0
        self.cat_project = self.env['tnq.finance.revenue.category']._tnq_by_kind('project')
        self.payroll_total = 0.0
        # cross-department work of autonomous staff: {(seller_dept, buyer_project): {...}}
        self.cross = {}

    # -- helpers --------------------------------------------------------
    def _item(self, bucket, amount, project=None, department=None, line_type='cost', hours=0.0, source='other',
              label=False, account_id=False, manual_cost_id=False, allocated=False, rule_id=False,
              revenue_category_id=False, internal=False, pending=False, charge_rule_id=False, entry_id=False):
        if project and not department:
            department = self.project_dept.get(project, False)
        self.items.append({
            'bucket_id': bucket.id if bucket else False, 'line_type': line_type,
            'project_id': project or False, 'department_id': department or False,
            'amount': amount, 'hours': hours, 'source': source, 'label': label or False,
            'account_id': account_id or False, 'manual_cost_id': manual_cost_id or False,
            'allocated': allocated, 'rule_id': rule_id or False,
            'revenue_category_id': revenue_category_id or False, 'internal': bool(internal),
            'pending': bool(pending), 'charge_rule_id': charge_rule_id or False, 'entry_id': entry_id or False,
        })

    def _route_company_bucket(self, bucket):
        """Bucket receiving a company-level (non-project) amount; 'payroll' for real payroll."""
        if not bucket:
            return self.b_overhead_default
        if bucket.kind in ('labor_variance', 'direct_labor', 'bench'):
            return 'payroll'
        if bucket.kind in ('direct_other', 'internal_purchase'):
            return self.b_overhead_default
        return bucket

    # -- main -----------------------------------------------------------
    def build(self):
        if not (self.b_labor and self.b_bench and self.b_overhead_default and self.b_direct_default):
            raise UserError(self.env._(
                "Missing cost buckets: at least one direct labor, other direct cost, overhead and bench bucket "
                "is required."))
        Project = self.env['project.project'].sudo().with_context(active_test=False)
        projects = Project.search([('company_id', 'in', [self.company.id, False])])
        self.projects = projects
        self.project_dept = {p.id: p.department_id.id for p in projects}
        self.project_billable = {p.id: p.engagement_type != 'internal' for p in projects}
        self.acc2project = {p.account_id.id: p.id for p in projects if p.account_id}
        Employee = self.env['hr.employee'].sudo()
        self.employees = Employee.search([('company_id', '=', self.company.id)])
        self.hc_by_dept = defaultdict(int)
        self.hc_by_dept_grade = defaultdict(lambda: defaultdict(int))
        for emp in self.employees:
            if emp.department_id:
                self.hc_by_dept[emp.department_id.id] += 1
                if emp.tnq_finance_grade_id:
                    self.hc_by_dept_grade[emp.department_id.id][emp.tnq_finance_grade_id.id] += 1
        self._mode_cache = {}
        self._unit_cache = {}

        self._timesheets()
        self._revenue()
        self._accrual()
        self._journal_costs()
        self._manual_costs()
        self._bench_capacity()
        self._revenue_entries()
        self._charges()
        self._allocate()
        self._variance()
        self._info()
        return self.items, self.warnings

    def _timesheets(self):
        lines = self.env['account.analytic.line'].sudo().search([
            ('project_id', '!=', False), ('employee_id', '!=', False),
            ('date', '>=', self.date_from), ('date', '<=', self.date_to),
            ('company_id', '=', self.company.id),
        ])
        find_rate = self.env['tnq.finance.cost.rate']._tnq_rate_finder(self.company)
        missing = set()
        labor = defaultdict(lambda: [0.0, 0.0])  # project -> [amount, hours]
        bench = defaultdict(lambda: [0.0, 0.0])  # department -> [amount, hours]
        cross_labor = defaultdict(lambda: [0.0, 0.0])  # seller department -> [amount, hours]
        cross = defaultdict(lambda: {'hours': 0.0, 'amount': 0.0, 'details': defaultdict(lambda: [0.0, 0.0])})
        timesheet_mode = self.company.tnq_finance_bench_mode == 'timesheet'
        for line in lines:
            rate = find_rate(line.employee_id, line.date)
            if not rate:
                missing.add(line.employee_id.name)
            cost = line.unit_amount * rate
            project = line.project_id.id
            if self.project_billable.get(project, True):
                project_dept = self.project_dept.get(project)
                emp_unit = self._unit(line.employee_id.department_id.id)
                if emp_unit and project_dept and emp_unit != self._unit(project_dept):
                    # staff of an autonomous unit working for another unit: labor stays with the seller unit,
                    # the work becomes an internal sale to confirm by the buyer department
                    seller = self.env['hr.department'].sudo().browse(emp_unit)
                    cross_labor[emp_unit][0] += cost
                    cross_labor[emp_unit][1] += line.unit_amount
                    markup = seller.tnq_finance_transfer_markup or self.company.tnq_finance_transfer_markup
                    value = cost * (1.0 + (markup or 0.0) / 100.0)
                    data = cross[(emp_unit, project)]
                    data['hours'] += line.unit_amount
                    data['amount'] += value
                    data['details'][line.employee_id.id][0] += line.unit_amount
                    data['details'][line.employee_id.id][1] += value
                else:
                    labor[project][0] += cost
                    labor[project][1] += line.unit_amount
                self.hours_by_project[project] += line.unit_amount
                self.people_by_project[project].add(line.employee_id.id)
                self.billable_hours_by_employee[line.employee_id.id] += line.unit_amount
                self.standard_labor_total += cost
            elif timesheet_mode:
                dept = line.employee_id.department_id.id
                bench[dept][0] += cost
                bench[dept][1] += line.unit_amount
                self.standard_labor_total += cost
        for project, (amount, hours) in labor.items():
            self._item(self.b_labor, self.currency.round(amount), project=project, hours=hours,
                       source='timesheet', label=self.env._("Timesheets at standard rate"))
        for dept, (amount, hours) in cross_labor.items():
            self._item(self.b_labor, self.currency.round(amount), department=dept, hours=hours,
                       source='cross', label=self.env._("Staff working for other units"))
        self.cross = {
            key: {'hours': round(data['hours'], 2), 'amount': self.currency.round(data['amount']),
                  'details': {emp: (round(h, 2), self.currency.round(a)) for emp, (h, a) in data['details'].items()}}
            for key, data in cross.items()
        }
        for dept, (amount, hours) in bench.items():
            self._item(self.b_bench, self.currency.round(amount), department=dept, hours=hours,
                       source='timesheet', label=self.env._("Non-billable hours at standard rate"))
        if missing:
            self.warnings.append(self.env._("No standard rate for: %s.", ', '.join(sorted(missing))))

    def _move_lines(self, domain):
        return self.env['account.move.line'].sudo().search([
            ('company_id', '=', self.company.id), ('parent_state', '=', 'posted'),
            ('date', '>=', self.date_from), ('date', '<=', self.date_to),
        ] + domain)

    def _project_shares(self, distribution):
        """[(project_id, pct)] for distribution keys containing a project analytic account."""
        shares = []
        for key, pct in (distribution or {}).items():
            for part in str(key).split(','):
                if part.isdigit() and int(part) in self.acc2project:
                    shares.append((self.acc2project[int(part)], float(pct)))
                    break
        return shares

    def _revenue(self):
        lines = self._move_lines([
            ('move_id.move_type', 'in', ('out_invoice', 'out_refund')),
            ('display_type', 'in', ('product', 'discount')),
            ('account_id.account_type', 'in', INCOME_TYPES),
        ])
        agg = defaultdict(float)
        for line in lines:
            revenue = -line.balance
            shares = self._project_shares(line.analytic_distribution)
            rest = 100.0 - sum(p for _, p in shares)
            for project, pct in shares:
                agg[(project, line.account_id.id)] += revenue * pct / 100.0
            if rest > 0.0001:
                agg[(False, line.account_id.id)] += revenue * rest / 100.0
        for (project, account_id), amount in agg.items():
            amount = self.currency.round(amount)
            if project:
                self.revenue_by_project[project] += amount
            self._item(False, amount, project=project, line_type='revenue', source='invoice',
                       label=self.env['account.account'].browse(account_id).display_name, account_id=account_id,
                       revenue_category_id=self.cat_project.id)

    def _accrual(self):
        if not self.company.tnq_finance_accrual:
            return
        AAL = self.env['account.analytic.line'].sudo()
        has_invoice_link = 'timesheet_invoice_id' in AAL._fields
        for project in self.projects.filtered(lambda p: p.engagement_type in ('tm', 'odc')):
            rate = project.tnq_finance_sale_rate or self.company.tnq_finance_sale_rate
            if not rate or not self.hours_by_project.get(project.id):
                continue
            if has_invoice_link:
                unbilled = sum(AAL.search([
                    ('project_id', '=', project.id), ('date', '>=', self.date_from), ('date', '<=', self.date_to),
                    ('timesheet_invoice_id', '=', False), ('employee_id', '!=', False)]).mapped('unit_amount'))
                accrued = unbilled * rate
            else:
                # Without sale_timesheet there is no link timesheet -> invoice: accrue the part of the
                # billable value of the month that is not invoiced in the same month.
                accrued = self.hours_by_project[project.id] * rate - self.revenue_by_project.get(project.id, 0.0)
            accrued = self.currency.round(accrued)
            if accrued > 0:
                self.revenue_by_project[project.id] += accrued
                self._item(False, accrued, project=project.id, line_type='revenue', source='accrual',
                           label=self.env._("Accrued unbilled T&M revenue"),
                           revenue_category_id=self.cat_project.id)

    def _journal_costs(self):
        bucket_accounts = self.buckets.account_ids
        lines = self._move_lines([
            ('display_type', 'not in', ('line_section', 'line_note', 'line_subsection')),
            '|', ('account_id.account_type', 'in', EXPENSE_TYPES), ('account_id', 'in', bucket_accounts.ids),
        ])
        acc_bucket = {}
        ana_bucket = {}
        for bucket in self.buckets:  # sequence order: first match wins
            for account in bucket.account_ids:
                acc_bucket.setdefault(account.id, bucket)
            for analytic in bucket.analytic_account_ids:
                ana_bucket.setdefault(analytic.id, bucket)
        agg = defaultdict(float)  # (bucket_id|'payroll', project, account) -> amount
        for line in lines:
            balance = line.balance
            if line.account_id.account_type in INCOME_TYPES and line.account_id.id not in acc_bucket:
                continue
            account_bucket = acc_bucket.get(line.account_id.id)
            if account_bucket and account_bucket.kind in ('labor_variance', 'direct_labor', 'bench'):
                agg[('payroll', False, line.account_id.id)] += balance
                continue
            distribution = line.analytic_distribution or {}
            shares = self._project_shares(distribution)
            used = sum(p for _, p in shares)
            for project, pct in shares:
                direct = account_bucket and account_bucket.kind in ('direct_other', 'internal_purchase')
                bucket = account_bucket if direct else self.b_direct_default
                agg[(bucket.id, project, line.account_id.id)] += balance * pct / 100.0
            # analytic buckets (only keys without a project account)
            for key, pct in distribution.items():
                parts = [int(p) for p in str(key).split(',') if p.isdigit()]
                if any(p in self.acc2project for p in parts):
                    continue
                bucket = next((ana_bucket[p] for p in parts if p in ana_bucket), None)
                if bucket:
                    target = self._route_company_bucket(bucket)
                    key_b = target if isinstance(target, str) else target.id
                    agg[(key_b, False, line.account_id.id)] += balance * float(pct) / 100.0
                    used += float(pct)
            rest = 100.0 - used
            if rest > 0.0001:
                target = self._route_company_bucket(account_bucket)
                key_b = target if isinstance(target, str) else target.id
                agg[(key_b, False, line.account_id.id)] += balance * rest / 100.0
        Bucket = self.env['tnq.finance.cost.bucket']
        for (bucket_id, project, account_id), amount in agg.items():
            amount = self.currency.round(amount)
            if not amount:
                continue
            if bucket_id == 'payroll':
                self.payroll_total += amount
                continue
            label = self.env['account.account'].browse(account_id).display_name
            self._item(Bucket.browse(bucket_id), amount, project=project, source='journal', label=label,
                       account_id=account_id)

    def _manual_costs(self):
        costs = self.env['tnq.finance.manual.cost'].sudo().search([
            ('company_id', '=', self.company.id), ('month', '=', self.date_from)])
        for cost in costs:
            bucket = cost.bucket_id
            label = cost.note or bucket.name
            if bucket.kind in ('labor_variance', 'direct_labor', 'bench'):
                self.payroll_total += cost.amount
                continue
            if bucket.kind in ('direct_other', 'internal_purchase') and not cost.project_id and not cost.department_id:
                bucket = self.b_overhead_default
            self._item(bucket, cost.amount, project=cost.project_id.id, department=cost.department_id.id,
                       source='manual', label=label, manual_cost_id=cost.id)

    def _bench_capacity(self):
        if self.company.tnq_finance_bench_mode != 'capacity':
            return
        Department = self.env['hr.department'].sudo()
        delivery = Department.search([('tnq_finance_delivery', '=', True), ('company_id', 'in', [self.company.id, False])])
        delivery = Department.search([('id', 'child_of', delivery.ids)]) if delivery else delivery
        population = self.employees.filtered(
            lambda e: e.department_id in delivery or e.id in self.billable_hours_by_employee)
        if not population:
            return
        start = datetime.combine(self.date_from, time.min)
        end = datetime.combine(self.cutoff + timedelta(days=1), time.min)
        capacity = population._get_work_days_data_batch(start, end)
        find_rate = self.env['tnq.finance.cost.rate']._tnq_rate_finder(self.company)
        bench = defaultdict(lambda: [0.0, 0.0])
        for emp in population:
            hours = (capacity.get(emp.id) or {}).get('hours', 0.0) - self.billable_hours_by_employee.get(emp.id, 0.0)
            if hours <= 0:
                continue
            cost = hours * find_rate(emp, self.date_from)
            bench[emp.department_id.id][0] += cost
            bench[emp.department_id.id][1] += hours
            self.standard_labor_total += cost
        for dept, (amount, hours) in bench.items():
            if amount:
                self._item(self.b_bench, self.currency.round(amount), department=dept, hours=round(hours, 2),
                           source='capacity', label=self.env._("Unbilled capacity at standard rate"))

    # -- revenue entries -----------------------------------------------
    def _revenue_entries(self):
        """Sync the cross-department sales, then add the lines of the month's revenue entries."""
        Entry = self.env['tnq.finance.revenue.entry'].sudo()
        Entry._tnq_sync_cross(self.period, self.cross)
        entries = Entry.search([('company_id', '=', self.company.id), ('month', '=', self.date_from),
                                ('state', 'in', ('to_confirm', 'rejected', 'confirmed'))], order='id')
        purchase_bucket = self.b_internal_purchase
        missing_bucket = False
        for entry in entries:
            amount = self.currency.round(entry.amount)
            if not amount:
                continue
            pending = entry.state != 'confirmed'
            category = entry.category_id
            seller_project = entry.project_id.id if entry.origin == 'manual' else False
            self._item(False, amount, project=seller_project, department=entry.seller_department_id.id,
                       line_type='revenue', source='entry', label=entry.name, revenue_category_id=category.id,
                       internal=category.internal, pending=pending, entry_id=entry.id)
            if not pending and seller_project and not category.internal:
                self.revenue_by_project[seller_project] += amount
            if not category.internal:
                continue
            if entry.buyer_kind == 'company':
                project, department = False, False
            else:
                project = entry.buyer_project_id.id or False
                department = entry.buyer_department_id.id or self.project_dept.get(project, False)
            if not purchase_bucket:
                missing_bucket = True
                continue
            self._item(purchase_bucket, amount, project=project, department=department, source='entry',
                       label=entry.name, internal=True, pending=pending, entry_id=entry.id)
        if missing_bucket:
            self.warnings.append(self.env._(
                "No internal purchase bucket: the buyer side of internal revenue entries was not recorded."))

    # -- internal charges ----------------------------------------------
    def _is_autonomous(self, dept_id):
        if not dept_id:
            return False
        if dept_id not in self._mode_cache:
            dept = self.env['hr.department'].sudo().with_context(active_test=False).browse(dept_id)
            self._mode_cache[dept_id] = dept._tnq_finance_effective_mode() == 'autonomous'
        return self._mode_cache[dept_id]

    def _unit(self, dept_id):
        """Autonomous unit of a department: its topmost ancestor (or itself) in autonomous mode, else False."""
        if not dept_id:
            return False
        if dept_id not in self._unit_cache:
            dept = self.env['hr.department'].sudo().with_context(active_test=False).browse(dept_id)
            unit = False
            while dept:
                if self._is_autonomous(dept.id):
                    unit = dept.id
                dept = dept.parent_id
            self._unit_cache[dept_id] = unit
        return self._unit_cache[dept_id]

    def _charges(self):
        """Charge lines of autonomous units and the company-level fee income.

        Charges are computed once per autonomous unit (``_unit``): head count, grades and revenue of the
        unit's whole sub-tree; the cost lines go on the unit department.
        """
        Rule = self.env['tnq.finance.charge.rule']
        Department = self.env['hr.department'].sudo().with_context(active_test=False)
        revenue = defaultdict(lambda: defaultdict(float))  # unit -> category -> amount
        for item in self.items:
            if item['line_type'] == 'revenue' and item['department_id'] and not item['pending'] \
                    and item['revenue_category_id']:
                unit = self._unit(item['department_id'])
                if unit:
                    revenue[unit][item['revenue_category_id']] += item['amount']
        headcount = defaultdict(int)
        by_grade = defaultdict(lambda: defaultdict(int))
        for dept, count in self.hc_by_dept.items():
            unit = self._unit(dept)
            if not unit:
                continue
            headcount[unit] += count
            for grade, grade_count in self.hc_by_dept_grade.get(dept, {}).items():
                by_grade[unit][grade] += grade_count
        for unit_id in sorted(set(headcount) | set(revenue)):
            unit = Department.browse(unit_id)
            if unit.company_id and unit.company_id != self.company:
                continue
            unit_revenue = revenue.get(unit_id, {})
            if not headcount.get(unit_id) and not any(unit_revenue.values()):
                continue
            stats = {'revenue_by_category': dict(unit_revenue), 'headcount': headcount.get(unit_id, 0),
                     'headcount_by_grade': dict(by_grade.get(unit_id, {}))}
            for rule in Rule._tnq_rules_for(self.company, unit, self.date_from):
                amount, basis_label = rule._tnq_compute(stats)
                if amount and rule.basis != 'percent' and self.days_elapsed < self.days_in_month:
                    amount = self.currency.round(amount * self.days_elapsed / self.days_in_month)
                    basis_label = self.env._("%(basis)s × %(days)s/%(total)s days", basis=basis_label,
                                             days=self.days_elapsed, total=self.days_in_month)
                if not amount:
                    continue
                label = f"{rule.name}: {basis_label}"
                parts = []
                if rule.spread_to_projects:
                    weights = {p: self.hours_by_project.get(p, 0.0) for p, d in self.project_dept.items()
                               if d and self.project_billable.get(p) and self._unit(d) == unit_id}
                    parts = self._split(amount, 0.0, weights)
                if parts:
                    for project, part, _hours in parts:
                        self._item(rule.bucket_id, part, project=project, department=unit_id, source='charge',
                                   label=label, internal=True, charge_rule_id=rule.id)
                else:
                    self._item(rule.bucket_id, amount, department=unit_id, source='charge', label=label,
                               internal=True, charge_rule_id=rule.id)
                self._item(False, amount, line_type='revenue', source='charge', label=rule.name,
                           internal=True, charge_rule_id=rule.id)

    # -- allocation ----------------------------------------------------
    def _split(self, amount, hours, weights):
        """Split amount (and hours) by weights; rounding remainder goes to the last share."""
        weights = {k: w for k, w in weights.items() if w and w > 0}
        total = sum(weights.values())
        if not total:
            return []
        keys = sorted(weights, key=lambda k: (k is False, k))
        result, done_amount, done_hours = [], 0.0, 0.0
        for index, key in enumerate(keys):
            if index == len(keys) - 1:
                part, part_hours = self.currency.round(amount - done_amount), round(hours - done_hours, 2)
            else:
                part = self.currency.round(amount * weights[key] / total)
                part_hours = round(hours * weights[key] / total, 2)
            done_amount += part
            done_hours += part_hours
            result.append((key, part, part_hours))
        return result

    def _dept_weights(self, basis, rule):
        """Step-1 weights, autonomous departments included exactly as if they were managed.

        The parts computed for autonomous departments are not booked to them (see ``_allocate``):
        they stay at company level (Shared services), so managed departments receive the same amounts
        whatever the finance mode of the other departments.
        """
        if basis == 'fixed' and rule:
            weights = defaultdict(float)
            for line in rule.line_ids:
                weights[line.department_id.id or False] += line.percentage
            return dict(weights)
        weights = defaultdict(float)
        if basis == 'headcount':
            weights.update(self.hc_by_dept)
        elif basis == 'hours':
            for project, hours in self.hours_by_project.items():
                if self.project_dept.get(project):
                    weights[self.project_dept[project]] += hours
        elif basis == 'revenue':
            for project, revenue in self.revenue_by_project.items():
                if self.project_dept.get(project):
                    weights[self.project_dept[project]] += max(revenue, 0.0)
        if rule and rule.department_ids:
            weights = {d: w for d, w in weights.items() if d in rule.department_ids.ids}
        return dict(weights)

    def _autonomous_share_label(self, label):
        share = self.env._("share of autonomous departments, kept in Shared services")
        return f"{label} ({share})" if label else share

    def _project_weights(self, basis, dept):
        candidates = [p for p, d in self.project_dept.items() if d == dept and self.project_billable.get(p)]
        if basis == 'hours':
            return {p: self.hours_by_project.get(p, 0.0) for p in candidates}
        if basis == 'revenue':
            return {p: max(self.revenue_by_project.get(p, 0.0), 0.0) for p in candidates}
        if basis == 'headcount':
            return {p: len(self.people_by_project.get(p, ())) for p in candidates}
        return {}

    def _allocate(self):
        Rule = self.env['tnq.finance.allocation.rule']
        Bucket = self.env['tnq.finance.cost.bucket']
        allocatable = ('overhead', 'bench', 'direct_other')
        final, dept_level = [], []
        for item in self.items:
            bucket = Bucket.browse(item['bucket_id']) if item['bucket_id'] else Bucket
            if item['line_type'] != 'cost' or item['project_id'] or bucket.kind not in allocatable:
                final.append(item)
            elif item['department_id']:
                dept_level.append(item)
            else:
                # step 1: company -> departments
                rule = Rule._tnq_rule_for(bucket, self.company)
                basis = rule.basis if rule else 'headcount'
                parts = self._split(item['amount'], item['hours'], self._dept_weights(basis, rule))
                if not parts and basis != 'headcount':
                    basis = 'headcount'
                    parts = self._split(item['amount'], item['hours'], self._dept_weights('headcount', rule))
                if not parts:
                    final.append(item)
                    continue
                kept_amount, kept_hours = 0.0, 0.0
                for dept, amount, hours in parts:
                    if not dept or self._is_autonomous(dept):
                        # share of autonomous departments: stays at company level (Shared services)
                        kept_amount += amount
                        kept_hours += hours
                        continue
                    dept_level.append(dict(item, department_id=dept, amount=amount, hours=hours, allocated=True,
                                           rule_id=rule.id or False, alloc_basis=basis))
                if kept_amount or kept_hours:
                    final.append(dict(item, amount=self.currency.round(kept_amount), hours=round(kept_hours, 2),
                                      allocated=False, label=self._autonomous_share_label(item.get('label'))))
        for item in dept_level:
            bucket = Bucket.browse(item['bucket_id'])
            rule = Rule._tnq_rule_for(bucket, self.company)
            basis = rule.project_basis if rule else 'hours'
            parts = []
            if basis != 'none':
                for candidate in (basis, 'hours', 'revenue'):
                    parts = self._split(item['amount'], item['hours'],
                                        self._project_weights(candidate, item['department_id']))
                    if parts:
                        break
            if not parts:
                final.append(item)
                continue
            for project, amount, hours in parts:
                final.append(dict(item, project_id=project, amount=amount, hours=hours, allocated=True,
                                  rule_id=rule.id or item.get('rule_id') or False))
        self.items = final

    def _variance(self):
        if not self.payroll_total or not self.b_variance:
            return
        variance = self.currency.round(self.payroll_total - self.standard_labor_total)
        self._item(self.b_variance, variance, source='variance',
                   label=self.env._("Real payroll %(real)s - standard labor %(std)s",
                                    real=self.currency.round(self.payroll_total),
                                    std=self.currency.round(self.standard_labor_total)))

    def _info(self):
        """Headcount / hours statistics, one line per project, department and company."""
        projects = {i['project_id'] for i in self.items if i['project_id']} | set(self.hours_by_project)
        for project in projects:
            self.items.append({
                'bucket_id': False, 'line_type': 'info', 'project_id': project,
                'department_id': self.project_dept.get(project, False), 'amount': 0.0,
                'hours': self.hours_by_project.get(project, 0.0), 'headcount': len(self.people_by_project.get(project, ())),
                'source': 'stat', 'label': False, 'account_id': False, 'manual_cost_id': False,
                'allocated': False, 'rule_id': False,
            })
        departments = {i['department_id'] for i in self.items if i['department_id']} | set(self.hc_by_dept)
        for dept in departments:
            self.items.append({
                'bucket_id': False, 'line_type': 'info', 'project_id': False, 'department_id': dept,
                'amount': 0.0, 'hours': 0.0, 'headcount': self.hc_by_dept.get(dept, 0),
                'source': 'stat', 'label': False, 'account_id': False, 'manual_cost_id': False,
                'allocated': False, 'rule_id': False,
            })
        self.items.append({
            'bucket_id': False, 'line_type': 'info', 'project_id': False, 'department_id': False,
            'amount': 0.0, 'hours': sum(self.hours_by_project.values()), 'headcount': len(self.employees),
            'source': 'stat', 'label': False, 'account_id': False, 'manual_cost_id': False,
            'allocated': False, 'rule_id': False,
        })

    # -- output ---------------------------------------------------------
    def to_line_vals(self, items):
        Bucket = self.env['tnq.finance.cost.bucket']
        grouped = {}
        keys = ('line_type', 'bucket_id', 'project_id', 'department_id', 'source', 'label', 'account_id',
                'manual_cost_id', 'allocated', 'rule_id', 'revenue_category_id', 'internal', 'pending',
                'charge_rule_id', 'entry_id')
        for item in items:
            key = tuple(item.get(k) for k in keys)
            entry = grouped.setdefault(key, {k: item.get(k) for k in keys} | {'amount': 0.0, 'hours': 0.0,
                                                                              'headcount': 0})
            entry['amount'] += item['amount']
            entry['hours'] += item.get('hours') or 0.0
            entry['headcount'] += item.get('headcount') or 0
            if item.get('alloc_basis'):
                entry['alloc_basis'] = item['alloc_basis']
        vals_list = []
        for entry in grouped.values():
            if entry['line_type'] != 'info' and not entry['amount'] and not entry['hours']:
                continue
            bucket = Bucket.browse(entry['bucket_id']) if entry['bucket_id'] else Bucket
            entry.update({
                'period_id': self.period.id, 'company_id': self.company.id,
                'amount': self.currency.round(entry['amount']), 'hours': round(entry['hours'], 2),
                'leader_visibility': bucket.leader_visibility if bucket else False,
                'manager_visibility': bucket.manager_visibility if bucket else False,
            })
            entry.setdefault('alloc_basis', False)
            vals_list.append(entry)
        return vals_list
