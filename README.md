# Management P&L

![Odoo 20.0](https://img.shields.io/badge/Odoo-20.0-714B67) ![License LGPL-3](https://img.shields.io/badge/license-LGPL--3-blue) ![Version 20.0.1.0.0](https://img.shields.io/badge/version-20.0.1.0.0-informational)

> Monthly P&L by project and department with standard labor cost, overhead allocation, bench, published periods and visibility-aware gray zones

Odoo 20.0 Community addon (`tnq_finance`), free under LGPL-3.

![Cover](tnq_finance/static/description/banner.png)

## Overview

A monthly management P&L by project and by department, for leaders and managers who run their unit like a business. Management figures only: no journal entries are created.

## Features

- **Two department modes**: Managed departments see revenue and direct costs. Autonomous departments run their own P&L and pay internal charges to the company.
- **Standard labor cost**: Direct labor is hours times a standard rate per grade, not salaries. Unbilled capacity shows as bench.
- **Internal charges**: Charge rules as a percentage of revenue, per head, per grade or a fixed amount, with validity dates.
- **Gray zones**: Choose per cost bucket and role how much is shown: full detail, one amount, lumped into other operating costs, or hidden but still counted, so leaders see what they can act on.
- **Cross-department work**: Hours worked for another unit become an internal sale. The buying department confirms it; until then it is a suspense item, with deadlines, reminders and escalation.
- **Monthly periods**: Compute, review and publish each month. The current month is shown as provisional, with fixed charges prorated by days elapsed. PDF export.

## Screenshots

P&L by department, with suspense items shown but not counted.

![P&L by department, with suspense items shown but not counted.](tnq_finance/static/description/finance_1_departments_screenshot.png)

An autonomous unit: revenue, direct costs, GM1, internal charges and unit result.

![An autonomous unit: revenue, direct costs, GM1, internal charges and unit result.](tnq_finance/static/description/finance_5_unit_pnl.png)

Shared services: overhead and how it is recovered.

![Shared services: overhead and how it is recovered.](tnq_finance/static/description/finance_2_shared_services.png)

Internal charge rules.

![Internal charge rules.](tnq_finance/static/description/finance_3_charge_rules.png)

Suspense items waiting for the buying department.

![Suspense items waiting for the buying department.](tnq_finance/static/description/finance_4_suspense.png)

## Getting started

1. Install Management P&L (it brings Invoicing, Expenses, Project and Timesheets).
2. Set the department mode, cost grades with standard rates, and charge rules under Finance > Configuration.
3. Create the month under Finance > Periods, compute it, review and publish.

## Requirements

Odoo 20 Community: account, hr_expense, project, hr_timesheet, with the free Optimize Base and Optimize Project Base modules.

Depends on: `tnq_project_base`, `account`, `hr_expense`.

## Installation

Clone this repository (branch `20.0`) and every repository of the modules it depends on into a folder of your `addons_path`, restart Odoo, update the apps list and install **Management P&L**. Modules of the suite are also available on the Odoo Apps store.

## The Optimize apps

- **Dashboard Builder** ([`tnq_dashboard`](https://github.com/MobileDoo/tnq_dashboard)): Configurable dashboards with templates for each role.
- **Skills and Shareable CV** ([`tnq_skills_cv`](https://github.com/MobileDoo/tnq_skills_cv)): Project history on resumes and secure CV links.
- **Role-based KPI** ([`tnq_kpi`](https://github.com/MobileDoo/tnq_kpi)): Monthly KPI for members, leaders, managers and CTO.
- **Management P&L** ([`tnq_finance`](https://github.com/MobileDoo/tnq_finance)): Department P&L for managed and autonomous units.

## License

LGPL-3. See [LICENSE](LICENSE).
