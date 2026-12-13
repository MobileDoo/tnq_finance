from odoo import api, models
from odoo.tools.misc import formatLang


class ReportPnlMonthly(models.AbstractModel):
    """Monthly P&L PDF, rendered for the *printing* user (same visibility as the screen report)."""
    _name = 'report.tnq_finance.report_pnl_monthly'
    _description = 'Monthly P&L report'

    @api.model
    def _get_report_values(self, docids, data=None):
        periods = self.env['tnq.finance.period'].browse(docids)
        periods.check_access('read')  # leaders/managers: published periods only
        Report = self.env['tnq.finance.report']
        level = Report._tnq_check_level()
        sections = {}
        for period in periods:
            month = period.month.isoformat()
            scopes = [('project', self.env._("P&L by project"))]
            if level in ('manager', 'executive'):
                scopes.append(('department', self.env._("P&L by department")))
            if level == 'executive':
                scopes.insert(0, ('company', self.env._("Company P&L")))
            with_company = Report.with_company(period.company_id)
            sections[period.id] = [
                (title, with_company.get_pnl_report(scope, month)) for scope, title in scopes
            ]
        currency = self.env.company.currency_id

        def money(value):
            if value is None or value is False:
                return '—'
            return formatLang(self.env, value, currency_obj=currency)

        def pct(value):
            return '%.1f %%' % (value or 0.0)

        return {
            'doc_ids': docids, 'doc_model': 'tnq.finance.period', 'docs': periods,
            'sections': sections, 'money': money, 'pct': pct, 'level': level,
        }
