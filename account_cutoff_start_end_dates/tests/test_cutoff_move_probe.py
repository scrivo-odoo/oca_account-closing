# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).
"""End-to-end probe: invoice with a service period -> cut-off lines ->
cut-off journal entry, checked on amounts, accounts, sides and dates."""

from datetime import date

from odoo import Command
from odoo.exceptions import UserError
from odoo.tests import tagged

from odoo.addons.account.tests.common import AccountTestInvoicingCommon


@tagged("post_install", "-at_install")
class TestCutoffMoveProbe(AccountTestInvoicingCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context=dict(cls.env.context, tracking_disable=True))
        data = cls.setup_other_company(name="Cutoff Probe Co")
        cls.company = data["company"]
        cls.env.user.write({"company_ids": [Command.link(cls.company.id)]})
        cls.expense_account = data["default_account_expense"]
        cls.revenue_account = data["default_account_revenue"]
        cls.misc_journal = data["default_journal_misc"]
        cls.purchase_journal = data["default_journal_purchase"]
        cls.sale_journal = data["default_journal_sale"]
        cls.prepaid_account = cls.env["account.account"].create(
            {
                "account_type": "asset_prepayments",
                "company_ids": [Command.set([cls.company.id])],
                "name": "Prepaid expenses",
                "code": "PRB.PRE",
            }
        )
        cls.accrued_account = cls.env["account.account"].create(
            {
                "account_type": "asset_current",
                "company_ids": [Command.set([cls.company.id])],
                "name": "Accrued revenue",
                "code": "PRB.ACR",
            }
        )
        cls.company.write(
            {
                "default_cutoff_journal_id": cls.misc_journal.id,
                "default_prepaid_expense_account_id": cls.prepaid_account.id,
                "default_accrued_revenue_account_id": cls.accrued_account.id,
                "accrual_taxes": False,
            }
        )
        cls.partner = cls.env["res.partner"].create({"name": "Probe partner"})

    def _invoice(self, move_type, journal, account, inv_date, amount, start, end):
        move = self.env["account.move"].create(
            {
                "company_id": self.company.id,
                "move_type": move_type,
                "journal_id": journal.id,
                "partner_id": self.partner.id,
                "invoice_date": inv_date,
                "date": inv_date,
                "invoice_line_ids": [
                    Command.create(
                        {
                            "name": "service",
                            "quantity": 1,
                            "price_unit": amount,
                            "account_id": account.id,
                            "tax_ids": [Command.clear()],
                            "start_date": start,
                            "end_date": end,
                        }
                    )
                ],
            }
        )
        move.action_post()
        return move

    def _cutoff(self, cutoff_type, cutoff_date):
        return self.env["account.cutoff"].create(
            {
                "company_id": self.company.id,
                "cutoff_type": cutoff_type,
                "cutoff_date": cutoff_date,
            }
        )

    def _move_lines(self, cutoff):
        """{account id: (debit, credit)} of the cut-off journal entry, one
        line per account."""
        lines = cutoff.move_id.line_ids
        self.assertEqual(len(lines), len(lines.account_id))
        return {line.account_id.id: (line.debit, line.credit) for line in lines}

    def test_prepaid_expense_move(self):
        # Service 01.04-30.06 = 91 days, 100 per day, billed in January.
        # Cut-off 30.04: 61 days (01.05-30.06) belong to later periods.
        self._invoice(
            "in_invoice",
            self.purchase_journal,
            self.expense_account,
            date(2026, 1, 15),
            9100.0,
            date(2026, 4, 1),
            date(2026, 6, 30),
        )
        cutoff = self._cutoff("prepaid_expense", date(2026, 4, 30))
        cutoff.get_lines()
        self.assertEqual(len(cutoff.line_ids), 1)
        line = cutoff.line_ids
        self.assertEqual((line.total_days, line.cutoff_days), (91, 61))
        self.assertEqual(line.cutoff_amount, 6100.0)

        cutoff.create_move()
        move = cutoff.move_id
        self.assertTrue(move)
        self.assertEqual(cutoff.state, "done")
        self.assertEqual(move.date, date(2026, 4, 30))
        self.assertEqual(move.journal_id, self.misc_journal)
        # Deferral: the prepaid asset is debited, the expense is credited back.
        self.assertEqual(
            self._move_lines(cutoff),
            {
                self.prepaid_account.id: (6100.0, 0.0),
                self.expense_account.id: (0.0, 6100.0),
            },
        )

    def test_accrued_revenue_move(self):
        # Billed in May for April: the whole service lies before the cut-off.
        self._invoice(
            "out_invoice",
            self.sale_journal,
            self.revenue_account,
            date(2026, 5, 10),
            3000.0,
            date(2026, 4, 1),
            date(2026, 4, 30),
        )
        # Billed in May for 16.04-15.05 (30 days): 15 days fall before 30.04.
        self._invoice(
            "out_invoice",
            self.sale_journal,
            self.revenue_account,
            date(2026, 5, 20),
            900.0,
            date(2026, 4, 16),
            date(2026, 5, 15),
        )
        cutoff = self._cutoff("accrued_revenue", date(2026, 4, 30))
        cutoff.get_lines()
        amounts = sorted(cutoff.line_ids.mapped("cutoff_amount"))
        self.assertEqual(amounts, [450.0, 3000.0])
        self.assertEqual(cutoff.total_cutoff_amount, 3450.0)

        cutoff.create_move()
        self.assertEqual(cutoff.move_id.date, date(2026, 4, 30))
        # Accrual: the receivable-like asset is debited, revenue is credited.
        self.assertEqual(
            self._move_lines(cutoff),
            {
                self.accrued_account.id: (3450.0, 0.0),
                self.revenue_account.id: (0.0, 3450.0),
            },
        )

    def test_no_source_lines_refuses_move(self):
        # Service fully before the cut-off and billed before it: nothing
        # to defer, so there are no lines and no journal entry.
        self._invoice(
            "in_invoice",
            self.purchase_journal,
            self.expense_account,
            date(2026, 3, 1),
            500.0,
            date(2026, 3, 1),
            date(2026, 3, 31),
        )
        cutoff = self._cutoff("prepaid_expense", date(2026, 4, 30))
        cutoff.get_lines()
        self.assertFalse(cutoff.line_ids)
        with self.assertRaises(UserError):
            cutoff.create_move()
        self.assertFalse(cutoff.move_id)
