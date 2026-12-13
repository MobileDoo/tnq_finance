"""Revenue entries outside invoices: manual entries and cross-department timesheet sales.

Internal entries (category flagged ``internal``) create, once confirmed by the buyer, a revenue line
for the seller department and an ``internal_purchase`` cost for the buyer (project, department or
company). Unconfirmed or rejected entries are suspense items: shown in the P&L but never counted.
"""
from collections import defaultdict

from dateutil.relativedelta import relativedelta

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.fields import Domain

PENDING_STATES = ('draft', 'to_confirm', 'rejected')
SETTLED_STATES = ('confirmed', 'written_off')
# fields only changed through the workflow methods (or by executives)
WORKFLOW_FIELDS = {'state', 'confirmed_by_id', 'confirmed_on', 'submitted_on', 'origin', 'hours', 'detail_ids',
                   'adjusted', 'company_id', 'carried_from_month', 'escalated_on'}


class OptFinanceRevenueEntry(models.Model):
    _name = 'tnq.finance.revenue.entry'
    _description = 'Revenue entry (internal or outside projects)'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'month desc, id desc'

    name = fields.Char(string='Description', required=True, tracking=True)
    month = fields.Date(required=True, tracking=True,
                        default=lambda self: fields.Date.context_today(self).replace(day=1),
                        help="Any day of the month; stored as the first day.")
    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company)
    currency_id = fields.Many2one(related='company_id.currency_id')
    category_id = fields.Many2one('tnq.finance.revenue.category', string='Revenue category', required=True,
                                  tracking=True)
    category_internal = fields.Boolean(related='category_id.internal')
    seller_department_id = fields.Many2one('hr.department', string='Seller department', required=True,
                                           tracking=True, index=True)
    project_id = fields.Many2one('project.project', string='Project', tracking=True,
                                 help="Manual entries: project of the seller. Cross-department timesheets: "
                                      "the buyer project.")
    buyer_kind = fields.Selection([('department', 'Department'), ('company', 'Company (shared services)')],
                                  default='department', required=True, tracking=True)
    buyer_department_id = fields.Many2one('hr.department', string='Buyer department', tracking=True, index=True)
    buyer_project_id = fields.Many2one('project.project', string='Buyer project', tracking=True)
    amount = fields.Monetary(currency_field='currency_id', tracking=True)
    origin = fields.Selection([('manual', 'Manual'), ('timesheet', 'Cross-department timesheets')],
                              default='manual', required=True, readonly=True)
    carried_from_month = fields.Date(
        string='Carried from', readonly=True, copy=False, tracking=True,
        help="Original month of an entry handled after the P&L of that month was published: it is recorded in "
             "the first open month instead (the published figures never change).")
    hours = fields.Float(readonly=True)
    detail_ids = fields.One2many('tnq.finance.revenue.entry.detail', 'entry_id', string='Details', readonly=True)
    state = fields.Selection([
        ('draft', 'Draft'), ('to_confirm', 'Waiting for confirmation'), ('confirmed', 'Confirmed'),
        ('rejected', 'Rejected'), ('written_off', 'Written off'),
    ], default='draft', required=True, tracking=True, copy=False, index=True)
    reject_reason = fields.Text(tracking=True, copy=False)
    confirmed_by_id = fields.Many2one('res.users', readonly=True, copy=False)
    confirmed_on = fields.Datetime(readonly=True, copy=False)
    submitted_on = fields.Datetime(readonly=True, copy=False)
    days_pending = fields.Integer(compute='_compute_days_pending')
    escalated_on = fields.Datetime(
        readonly=True, copy=False, tracking=True,
        help="Not confirmed within the deadline (Finance settings): escalated to an executive on this date.")
    adjusted = fields.Boolean(readonly=True, copy=False,
                              help="Amount set by an executive: recomputing the period keeps it.")
    tnq_in_my_scope = fields.Boolean(compute='_compute_tnq_in_my_scope', search='_search_tnq_in_my_scope',
                                     help="Technical: entry of a department managed by the current user.")
    tnq_awaiting_me = fields.Boolean(string='Waiting for my confirmation', compute='_compute_tnq_awaiting_me',
                                     search='_search_tnq_awaiting_me',
                                     help="Waiting for confirmation and confirmed by the current user: manager of "
                                          "the buyer department, or executive for ad-hoc entries and sales to the "
                                          "company.")
    can_confirm = fields.Boolean(compute='_compute_tnq_awaiting_me',
                                 help="Technical: the current user may confirm or reject the entry.")
    is_executive = fields.Boolean(compute='_compute_tnq_awaiting_me', help="Technical: the current user is an executive.")
    is_seller_manager = fields.Boolean(compute='_compute_tnq_awaiting_me',
                                       help="Technical: the current user manages the seller department.")

    @api.depends('state', 'submitted_on')
    def _compute_days_pending(self):
        today = fields.Date.context_today(self)
        for entry in self:
            if entry.state in ('to_confirm', 'rejected') and entry.submitted_on:
                entry.days_pending = (today - entry.submitted_on.date()).days
            else:
                entry.days_pending = 0

    # ------------------------------------------------------------------
    # Scope (used by the manager access rule)
    # ------------------------------------------------------------------
    def _tnq_user_scope(self):
        """(seller department ids, buyer department ids) the current user may access."""
        managed = self.env.user._tnq_managed_departments()
        autonomous = managed.filtered(lambda d: d._tnq_finance_effective_mode() == 'autonomous')
        return autonomous.ids, managed.ids

    @api.depends_context('uid')
    def _compute_tnq_in_my_scope(self):
        sellers, buyers = self._tnq_user_scope()
        for entry in self:
            entry.tnq_in_my_scope = (entry.seller_department_id.id in sellers
                                     or entry.buyer_department_id.id in buyers)

    def _search_tnq_in_my_scope(self, operator, value):
        if operator not in ('=', '!=') or not isinstance(value, bool):
            raise UserError(self.env._("Unsupported search on %s.", 'tnq_in_my_scope'))
        sellers, buyers = self._tnq_user_scope()
        domain = ['|', ('seller_department_id', 'in', sellers), ('buyer_department_id', 'in', buyers)]
        if (operator == '=') != value:
            domain = ['!', *domain]
        return domain

    @api.depends_context('uid')
    @api.depends('state', 'category_id', 'buyer_kind', 'buyer_department_id', 'seller_department_id')
    def _compute_tnq_awaiting_me(self):
        executive = self._tnq_is_executive()
        managed = self.env.user._tnq_managed_departments()
        sellers = self._tnq_user_scope()[0]
        for entry in self:
            if executive:
                can = True
            elif not entry.category_id.internal or entry.buyer_kind == 'company' or not entry.buyer_department_id:
                can = False
            else:
                can = entry.buyer_department_id in managed
            entry.can_confirm = can
            entry.is_executive = executive
            entry.is_seller_manager = entry.seller_department_id.id in sellers
            if executive:
                # same rule as the confirmation activity (_tnq_confirmer_user): buyer without manager -> executive
                entry.tnq_awaiting_me = entry.state == 'to_confirm' and (
                    entry._tnq_needs_executive() or entry.buyer_department_id in managed
                    or not entry.buyer_department_id.sudo().manager_id.user_id)
            else:
                entry.tnq_awaiting_me = entry.state == 'to_confirm' and can

    def _search_tnq_awaiting_me(self, operator, value):
        if operator not in ('=', '!=') or not isinstance(value, bool):
            raise UserError(self.env._("Unsupported search on %s.", 'tnq_awaiting_me'))
        domain = (Domain('category_id.internal', '=', True) & Domain('buyer_kind', '=', 'department')
                  & Domain('buyer_department_id', 'in', self.env.user._tnq_managed_departments().ids))
        if self._tnq_is_executive():
            # same rule as the confirmation activity (_tnq_confirmer_user): buyer without manager -> executive
            domain |= (Domain('category_id.internal', '=', False) | Domain('buyer_kind', '=', 'company')
                       | Domain('buyer_department_id', '=', False)
                       | Domain('buyer_department_id.manager_id', '=', False)
                       | Domain('buyer_department_id.manager_id.user_id', '=', False))
        domain = Domain('state', '=', 'to_confirm') & domain
        if (operator == '=') != value:
            domain = ~domain
        return domain

    # ------------------------------------------------------------------
    # Constraints / CRUD
    # ------------------------------------------------------------------
    @api.constrains('category_id', 'buyer_kind', 'buyer_department_id', 'seller_department_id')
    def _check_buyer(self):
        for entry in self:
            if not entry.category_id.internal:
                continue
            if entry.buyer_kind == 'department' and not entry.buyer_department_id:
                raise ValidationError(self.env._(
                    "Internal revenue needs a buyer: a department or the company (shared services)."))
            if entry.buyer_kind == 'department' and entry.buyer_department_id == entry.seller_department_id:
                raise ValidationError(self.env._("The buyer department must differ from the seller department."))

    def _tnq_is_executive(self):
        return self.env.su or self.env.user.has_group('tnq_base.group_executive')

    @api.model_create_multi
    def create(self, vals_list):
        executive = self._tnq_is_executive()
        sellers = None if executive else self._tnq_user_scope()[0]
        for vals in vals_list:
            if vals.get('month'):
                vals['month'] = fields.Date.to_date(vals['month']).replace(day=1)
            if not executive:
                protected = WORKFLOW_FIELDS - {'company_id', 'state'}
                if set(vals) & protected or vals.get('state', 'draft') != 'draft':
                    raise AccessError(self.env._("Only executives can create entries in this state."))
                if vals.get('seller_department_id') not in sellers:
                    raise AccessError(self.env._(
                        "You can only create entries for an autonomous department you manage."))
        return super().create(vals_list)

    def write(self, vals):
        if vals.get('month'):
            vals['month'] = fields.Date.to_date(vals['month']).replace(day=1)
        technical = {f for f in vals if f.startswith(('message_', 'activity_'))}
        if not self._tnq_is_executive() and set(vals) - technical:
            vals_keys = set(vals) - technical
            if vals_keys <= {'reject_reason'}:
                if not all(entry._tnq_can_confirm() for entry in self):
                    raise AccessError(self.env._("You cannot change this entry."))
            else:
                if vals_keys & WORKFLOW_FIELDS:
                    raise AccessError(self.env._(
                        "Use the confirmation buttons to change the status of an entry."))
                if not all(e.state == 'draft' and e.origin == 'manual' and e._tnq_is_seller_manager() for e in self):
                    raise AccessError(self.env._(
                        "Only draft manual entries of a department you manage can be modified."))
                if 'seller_department_id' in vals and vals['seller_department_id'] not in self._tnq_user_scope()[0]:
                    raise AccessError(self.env._(
                        "You can only create entries for an autonomous department you manage."))
        return super().write(vals)

    def unlink(self):
        if not self._tnq_is_executive():
            if not all(e.state == 'draft' and e.origin == 'manual' and e._tnq_is_seller_manager() for e in self):
                raise AccessError(self.env._("Only draft manual entries of a department you manage can be deleted."))
        return super().unlink()

    # ------------------------------------------------------------------
    # Permissions
    # ------------------------------------------------------------------
    def _tnq_needs_executive(self):
        """Ad-hoc / non-internal entries and sales to the company are confirmed by executives only."""
        self.ensure_one()
        return not self.category_id.internal or self.buyer_kind == 'company' or not self.buyer_department_id

    def _tnq_can_confirm(self):
        self.ensure_one()
        if self._tnq_is_executive():
            return True
        if self._tnq_needs_executive():
            return False
        return self.buyer_department_id in self.env.user._tnq_managed_departments()

    def _tnq_is_seller_manager(self):
        self.ensure_one()
        return self.seller_department_id.id in self._tnq_user_scope()[0]

    def _tnq_check_confirm(self):
        for entry in self:
            if not entry._tnq_can_confirm():
                if entry._tnq_needs_executive():
                    raise AccessError(self.env._("Only executives can confirm or reject the entry %s.", entry.name))
                raise AccessError(self.env._(
                    "Only the manager of the buyer department can confirm or reject the entry %s.", entry.name))

    def _tnq_check_executive(self):
        if not self._tnq_is_executive():
            raise AccessError(self.env._("Only executives can resolve suspense items."))

    def _tnq_carry_to_open_month(self):
        """Entries of a published month are recorded in the first open month after it.

        The published P&L never changes: the entry moves to the first month (after its own) whose period
        is not published (no period = open); ``carried_from_month`` keeps the original month.
        """
        Period = self.env['tnq.finance.period'].sudo()
        for entry in self:
            published = set(Period.search([('company_id', '=', entry.company_id.id), ('state', '=', 'published'),
                                           ('month', '>=', entry.month)]).mapped('month'))
            if entry.month not in published:
                continue
            old = entry.month
            target = old
            while target in published:
                target += relativedelta(months=1)
            entry.sudo().write({'month': target, 'carried_from_month': entry.carried_from_month or old})
            entry.message_post(body=self.env._("The period %(old)s is published: recorded in the period %(new)s.",
                                               old=old.strftime('%Y-%m'), new=target.strftime('%Y-%m')))

    def _tnq_check_state(self, states):
        for entry in self:
            if entry.state not in states:
                raise UserError(self.env._("The entry %(entry)s is not in a suitable status (%(state)s).",
                                           entry=entry.name, state=entry.state))

    # ------------------------------------------------------------------
    # Activities
    # ------------------------------------------------------------------
    def _tnq_executive_user(self):
        group = self.env.ref('tnq_base.group_executive')
        users = group.sudo().all_user_ids.filtered(
            lambda u: u.active and not u.share and self.company_id in u.company_ids).sorted('id')
        return users[:1]

    def _tnq_confirmer_user(self):
        self.ensure_one()
        if not self._tnq_needs_executive():
            user = self.buyer_department_id.sudo().manager_id.user_id
            if user and user.active:
                return user
        return self._tnq_executive_user()

    def _tnq_deadline(self):
        self.ensure_one()
        return fields.Date.context_today(self) + relativedelta(days=max(self.company_id.tnq_finance_confirm_days, 0))

    def _tnq_schedule_confirmation(self):
        for entry in self.sudo():
            user = entry._tnq_confirmer_user()
            if not user:
                continue
            entry.activity_schedule(
                'mail.mail_activity_data_todo', date_deadline=entry._tnq_deadline(), user_id=user.id,
                summary=self.env._("Confirm the revenue entry"),
                note=self.env._("%(seller)s asks you to confirm: %(entry)s",
                                seller=entry.seller_department_id.name, entry=entry.name))

    def _tnq_schedule_resolution(self, summary, note):
        """To-do for an executive: a suspense item (rejected or overdue) to resolve."""
        for entry in self.sudo():
            user = entry._tnq_executive_user()
            if user:
                entry.activity_schedule('mail.mail_activity_data_todo', date_deadline=entry._tnq_deadline(),
                                        user_id=user.id, summary=summary, note=note)

    @api.model
    def _cron_tnq_escalate_overdue(self):
        """Entries waiting for confirmation beyond the company deadline go to an executive (once)."""
        now = fields.Datetime.now()
        entries = self.sudo().search([('state', '=', 'to_confirm'), ('escalated_on', '=', False),
                                      ('submitted_on', '!=', False)])
        overdue = entries.filtered(lambda e: e.submitted_on + relativedelta(
            days=max(e.company_id.tnq_finance_confirm_days, 0)) <= now)
        for entry in overdue:
            confirmer = entry._tnq_confirmer_user()
            executive = entry._tnq_executive_user()
            entry.write({'escalated_on': now})
            entry.message_post(body=self.env._(
                "Not confirmed within %(days)s days by %(user)s: escalated to the executives.",
                days=entry.company_id.tnq_finance_confirm_days, user=confirmer.name or '-'))
            if executive and executive != confirmer:
                entry._tnq_schedule_resolution(
                    self.env._("Overdue confirmation"),
                    self.env._("%(buyer)s has not confirmed: %(entry)s. Confirm, adjust or follow up.",
                               buyer=entry.buyer_department_id.name or '-', entry=entry.name))
        return overdue

    def _tnq_close_activities(self):
        self.sudo().activity_unlink(['mail.mail_activity_data_todo'])

    # ------------------------------------------------------------------
    # Workflow
    # ------------------------------------------------------------------
    def action_submit(self):
        self._tnq_check_state(('draft',))
        for entry in self:
            if not (entry._tnq_is_executive() or entry._tnq_is_seller_manager()):
                raise AccessError(self.env._("Only the seller department manager can submit the entry %s.",
                                             entry.name))
        self._tnq_carry_to_open_month()
        self.sudo().write({'state': 'to_confirm', 'submitted_on': fields.Datetime.now()})
        self._tnq_schedule_confirmation()
        return True

    def action_confirm(self):
        self._tnq_check_state(('to_confirm',))
        self._tnq_check_confirm()
        self._tnq_carry_to_open_month()
        self.sudo().write({'state': 'confirmed', 'confirmed_by_id': self.env.uid,
                           'confirmed_on': fields.Datetime.now()})
        self._tnq_close_activities()
        for entry in self:
            entry.message_post(body=self.env._("Confirmed by %s.", self.env.user.name))
        return True

    def action_reject(self, reason=None):
        self._tnq_check_state(('to_confirm',))
        self._tnq_check_confirm()
        self._tnq_carry_to_open_month()
        for entry in self:
            reason_text = reason or entry.reject_reason
            if not reason_text or not reason_text.strip():
                raise UserError(self.env._("Give the reason of the rejection first."))
            entry.sudo().write({'state': 'rejected', 'reject_reason': reason_text})
            entry.message_post(body=self.env._("Rejected by %(user)s: %(reason)s",
                                               user=self.env.user.name, reason=reason_text))
        self._tnq_close_activities()
        for entry in self:
            entry._tnq_schedule_resolution(
                self.env._("Resolve the suspense item"),
                self.env._("Rejected by %(user)s: %(entry)s. Assign it to the buyer, adjust it or write it off.",
                           user=self.env.user.name, entry=entry.name))
        return True

    def action_assign_to_buyer(self):
        self._tnq_check_executive()
        self._tnq_check_state(('rejected',))
        self._tnq_carry_to_open_month()
        self.sudo().write({'state': 'confirmed', 'confirmed_by_id': self.env.uid,
                           'confirmed_on': fields.Datetime.now()})
        self._tnq_close_activities()
        for entry in self:
            entry.message_post(body=self.env._("Assigned to the buyer by %s.", self.env.user.name))
        return True

    def action_write_off(self):
        self._tnq_check_executive()
        self._tnq_check_state(('rejected',))
        self._tnq_carry_to_open_month()
        self.sudo().write({'state': 'written_off'})
        self._tnq_close_activities()
        for entry in self:
            entry.message_post(body=self.env._(
                "Written off by %s: the cost stays with the seller, no revenue.", self.env.user.name))
        return True

    def action_adjust(self, amount):
        self._tnq_check_executive()
        self._tnq_check_state(('rejected', 'to_confirm'))
        self._tnq_carry_to_open_month()
        for entry in self:
            old = entry.amount
            entry.sudo().write({'amount': amount, 'adjusted': True, 'state': 'to_confirm',
                                'submitted_on': fields.Datetime.now(), 'escalated_on': False})
            entry.message_post(body=self.env._(
                "Amount adjusted by %(user)s from %(old)s to %(new)s and sent again for confirmation.",
                user=self.env.user.name, old=old, new=amount))
        self._tnq_close_activities()
        self._tnq_schedule_confirmation()
        return True

    # ------------------------------------------------------------------
    # Cross-department timesheets (called by the period builder, superuser)
    # ------------------------------------------------------------------
    @api.model
    def _tnq_sync_cross(self, period, cross):
        """Create / update the timesheet-generated internal sales of the period's month.

        :param cross: ``{(seller_dept_id, buyer_project_id): {'hours', 'amount',
            'details': {employee_id: (hours, amount)}}}``

        Confirmed and written-off entries are never touched; for each key one pending entry holds the
        remainder (total minus settled entries). Without remainder, or when the key disappeared, the
        pending entry is deleted.

        Entries carried to a later month (``carried_from_month``, see ``_tnq_carry_to_open_month``) still
        hold their hours of the original month: they are subtracted from its remainder, whatever their
        state, and never touched here (in their new month they produce their own lines as usual).
        """
        Entry = self.sudo().with_context(mail_create_nolog=True, tracking_disable=True)
        currency = period.company_id.currency_id
        company_domain = [('company_id', '=', period.company_id.id), ('origin', '=', 'timesheet')]
        existing = Entry.search(company_domain + [('month', '=', period.month), ('carried_from_month', '=', False)])
        carried_out = Entry.search(company_domain + [('carried_from_month', '=', period.month)])
        by_key = defaultdict(lambda: Entry)
        for entry in existing:
            by_key[(entry.seller_department_id.id, entry.buyer_project_id.id)] |= entry
        held_by_key = defaultdict(lambda: Entry)
        for entry in carried_out:
            held_by_key[(entry.seller_department_id.id, entry.buyer_project_id.id)] |= entry
        category = self.env['tnq.finance.revenue.category']._tnq_by_kind('internal_sale') if cross else None
        if cross and not category:
            raise UserError(self.env._("No revenue category of kind 'Sale to another unit': create one first."))
        to_delete = Entry
        created = Entry
        hours_notes = []
        for key, data in cross.items():
            entries = by_key.pop(key, Entry)
            settled = entries.filtered(lambda e: e.state in SETTLED_STATES)
            pending = entries - settled
            settled_hours = defaultdict(float)
            for detail in (settled | held_by_key.get(key, Entry)).detail_ids:
                settled_hours[detail.employee_id.id] += detail.hours
            details = []
            for employee_id, (hours, amount) in sorted(data['details'].items()):
                rest = round(hours - settled_hours.get(employee_id, 0.0), 2)
                if rest <= 0:
                    continue
                rest_amount = currency.round(amount * rest / hours) if hours else 0.0
                details.append({'employee_id': employee_id, 'hours': rest, 'amount': rest_amount})
            total_hours = round(sum(d['hours'] for d in details), 2)
            total_amount = currency.round(sum(d['amount'] for d in details))
            if total_hours <= 0:
                to_delete |= pending
                continue
            keep, extra = pending[:1], pending[1:]
            to_delete |= extra
            vals = {'hours': total_hours, 'detail_ids': [(5, 0, 0)] + [(0, 0, d) for d in details]}
            if keep:
                if not keep.adjusted:
                    vals['amount'] = total_amount
                elif round(keep.hours - total_hours, 2):
                    hours_notes.append((keep, keep.hours, total_hours))
                if keep.state == 'draft':
                    vals.update(state='to_confirm', submitted_on=fields.Datetime.now())
                keep.write(vals)
            else:
                seller = self.env['hr.department'].browse(key[0])
                project = self.env['project.project'].browse(key[1])
                created |= Entry.create(dict(vals, **{
                    'name': self.env._("%(seller)s staff on %(project)s", seller=seller.name,
                                       project=project.display_name),
                    'month': period.month, 'company_id': period.company_id.id, 'category_id': category.id,
                    'seller_department_id': seller.id, 'buyer_kind': 'department',
                    'buyer_department_id': project.department_id.id, 'project_id': project.id,
                    'buyer_project_id': project.id, 'amount': total_amount, 'origin': 'timesheet',
                    'state': 'to_confirm', 'submitted_on': fields.Datetime.now(),
                }))
        for entries in by_key.values():
            to_delete |= entries.filtered(lambda e: e.state in PENDING_STATES)
        to_delete.unlink()
        for entry, old_hours, new_hours in hours_notes:
            entry.message_post(body=self.env._(
                "Hours changed from %(old)s to %(new)s by the recomputation; the adjusted amount %(amount)s is kept.",
                old=old_hours, new=new_hours, amount=entry.amount))
        created.with_context(tracking_disable=False)._tnq_schedule_confirmation()
        return created


class OptFinanceRevenueEntryDetail(models.Model):
    _name = 'tnq.finance.revenue.entry.detail'
    _description = 'Revenue entry detail (person x hours)'
    _order = 'entry_id, id'

    entry_id = fields.Many2one('tnq.finance.revenue.entry', required=True, ondelete='cascade', index=True)
    currency_id = fields.Many2one(related='entry_id.currency_id')
    employee_id = fields.Many2one('hr.employee', required=True)
    hours = fields.Float()
    # per-person value = hours x standard rate: executives only (standard rates are confidential, spec 4.7)
    amount = fields.Monetary(currency_field='currency_id', groups='tnq_base.group_executive')


class OptFinanceRevenueEntryWizard(models.TransientModel):
    """Reject an entry with a reason, or (executives) adjust its amount and send it again."""
    _name = 'tnq.finance.revenue.entry.wizard'
    _description = 'Reject or adjust a revenue entry'

    entry_id = fields.Many2one('tnq.finance.revenue.entry', required=True, ondelete='cascade')
    mode = fields.Selection([('reject', 'Reject'), ('adjust', 'Adjust the amount')], required=True,
                            default='reject')
    currency_id = fields.Many2one(related='entry_id.currency_id')
    reason = fields.Text(string='Reason')
    amount = fields.Monetary(string='New amount', currency_field='currency_id')

    def action_apply(self):
        self.ensure_one()
        if self.mode == 'reject':
            if not (self.reason or '').strip():
                raise UserError(self.env._("Give the reason of the rejection first."))
            self.entry_id.action_reject(reason=self.reason.strip())
        else:
            self.entry_id.action_adjust(self.amount)
        return {'type': 'ir.actions.act_window_close'}
