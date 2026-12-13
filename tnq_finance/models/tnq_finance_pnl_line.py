from odoo import api, fields, models

from .tnq_finance_bucket import VISIBILITY


class OptFinancePnlLine(models.Model):
    """Snapshot line of a period's P&L (executive-only model).

    Leaders and managers have NO access to this model (see security/ir.access.csv): they read
    viewer-specific aggregates through ``tnq.finance.report``, already transformed according to
    the bucket visibility of their level, for published periods and their scope only.
    """
    _name = 'tnq.finance.pnl.line'
    _description = 'P&L snapshot line'
    _order = 'period_id desc, department_id, project_id, line_type desc, bucket_sequence, id'

    period_id = fields.Many2one('tnq.finance.period', required=True, ondelete='cascade', index=True)
    company_id = fields.Many2one('res.company', required=True, index=True)
    currency_id = fields.Many2one(related='company_id.currency_id')
    date = fields.Date(related='period_id.month', store=True, string='Month')
    state = fields.Selection(related='period_id.state', store=True, string='Period status')
    department_id = fields.Many2one('hr.department', index=True)
    project_id = fields.Many2one('project.project', index=True)
    bucket_id = fields.Many2one('tnq.finance.cost.bucket', index=True)
    bucket_kind = fields.Selection(related='bucket_id.kind', store=True, string='Kind')
    bucket_sequence = fields.Integer(related='bucket_id.sequence', store=True)
    line_type = fields.Selection([('revenue', 'Revenue'), ('cost', 'Cost'), ('info', 'Statistics')],
                                 required=True, index=True)
    amount = fields.Monetary(currency_field='currency_id')
    hours = fields.Float()
    headcount = fields.Integer()
    source = fields.Selection([
        ('invoice', 'Customer invoices'), ('accrual', 'Accrued revenue'), ('timesheet', 'Timesheets'),
        ('capacity', 'Unbilled capacity'), ('journal', 'Journal items'), ('manual', 'Manual cost'),
        ('variance', 'Labor variance'), ('stat', 'Statistics'), ('other', 'Other'),
        ('charge', 'Internal charge'), ('entry', 'Revenue entry'), ('cross', 'Cross-department timesheets'),
    ], required=True, default='other')
    revenue_category_id = fields.Many2one('tnq.finance.revenue.category', index=True)
    internal = fields.Boolean(help="One side of an internal pair or a charge: eliminated at company scope.")
    pending = fields.Boolean(help="Suspense amount: shown but never counted in the margins.")
    label = fields.Char()
    account_id = fields.Many2one('account.account')
    manual_cost_id = fields.Many2one('tnq.finance.manual.cost', ondelete='set null')
    allocated = fields.Boolean()
    alloc_basis = fields.Char(string='Allocation basis')
    rule_id = fields.Many2one('tnq.finance.allocation.rule', ondelete='set null')
    entry_id = fields.Many2one('tnq.finance.revenue.entry', ondelete='set null', string='Revenue entry',
                               index='btree_not_null')
    charge_rule_id = fields.Many2one('tnq.finance.charge.rule', ondelete='set null', string='Charge rule')
    leader_visibility = fields.Selection(VISIBILITY, help="Snapshot of the bucket visibility at compute time.")
    manager_visibility = fields.Selection(VISIBILITY, help="Snapshot of the bucket visibility at compute time.")

    # ------------------------------------------------------------------
    # Drill-down (executive)
    # ------------------------------------------------------------------
    def action_open_sources(self):
        """Open the journal items, manual cost or timesheets behind this line."""
        self.ensure_one()
        period = self.period_id
        if self.manual_cost_id:
            return {
                'type': 'ir.actions.act_window', 'res_model': 'tnq.finance.manual.cost',
                'res_id': self.manual_cost_id.id, 'view_mode': 'form', 'views': [(False, 'form')],
            }
        if self.source in ('invoice', 'journal') and self.account_id:
            domain = [('account_id', '=', self.account_id.id), ('parent_state', '=', 'posted'),
                      ('date', '>=', period.month), ('date', '<=', period.date_to),
                      ('company_id', '=', self.company_id.id)]
            if self.project_id.account_id and not self.allocated:
                domain.append(('analytic_distribution', 'in', [self.project_id.account_id.id]))
            return {
                'type': 'ir.actions.act_window', 'name': self.env._("Journal items"),
                'res_model': 'account.move.line', 'view_mode': 'list,form', 'views': [(False, 'list'), (False, 'form')],
                'domain': domain,
            }
        if self.source == 'timesheet' and self.project_id:
            return {
                'type': 'ir.actions.act_window', 'name': self.env._("Timesheets"),
                'res_model': 'account.analytic.line', 'view_mode': 'list,form', 'views': [(False, 'list'), (False, 'form')],
                'domain': [('project_id', '=', self.project_id.id), ('date', '>=', period.month),
                           ('date', '<=', period.date_to)],
            }
        return False

    # ------------------------------------------------------------------
    # Python API for other modules (KPI bridge, dashboards)
    # ------------------------------------------------------------------
    @api.model
    def _tnq_finance_figures(self, scope, record_ids, date_from, date_to):
        """Aggregated finance figures for projects, departments or companies.

        :param scope: ``'project'``, ``'department'`` or ``'company'``
        :param record_ids: ids of project.project / hr.department / res.company (list or recordset);
            empty means every record of the scope the caller may see
        :param date_from, date_to: dates (or ISO strings); every period whose month starts in
            [first day of date_from's month, date_to] is included
        :return: dict with keys ``revenue``, ``direct_cost``, ``gm1``, ``gm1_pct``, ``overhead``
            (overhead + bench), ``charges`` (internal charges of autonomous departments),
            ``internal_revenue`` (confirmed internal revenue included in ``revenue``),
            ``gm2`` (= gm1 - overhead - charges), ``unit_result`` (= gm2), ``gm2_pct``,
            ``headcount`` (average per month), ``revenue_per_head``, ``months`` (number of periods
            used), ``currency_id``. Percentages are 0-100.

        Pending (unconfirmed / rejected) internal amounts are never counted. The company scope
        eliminates internal lines (internal sales and purchases, charges and their fee income).
        Non-executive callers get zeros for departments in *managed* finance mode and for the
        projects of managed departments; superuser callers (e.g. the KPI bridge) must apply
        that rule themselves.

        Only published periods are used, and record_ids are restricted to the caller's scope
        (``res.users._tnq_scope_projects`` / ``_tnq_managed_departments``; company scope is
        executive-only), unless the environment is superuser or the user is an executive (who
        also gets computed, not yet published periods). Totals are visibility-safe: GM2 always
        includes hidden and lumped overhead so margins are truthful, and no bucket detail is returned.
        """
        if scope not in ('project', 'department', 'company'):
            raise ValueError("scope must be 'project', 'department' or 'company'")
        if isinstance(record_ids, models.BaseModel):
            record_ids = record_ids.ids
        return self.env['tnq.finance.report']._tnq_figures(scope, list(record_ids or []), date_from, date_to)
