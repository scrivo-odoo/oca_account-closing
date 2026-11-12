# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).
"""Smoke on a database with the Latvian chart of accounts: a year of
entries on real chart accounts -> closing template -> wizard -> posted
closing entry. The profit and loss is selected by account type, not by
the code patterns the closing is configured with."""

from datetime import date
from unittest import SkipTest

from odoo import Command
from odoo.tests import Form, TransactionCase, tagged

PL_TYPES = (
    "income",
    "income_other",
    "expense",
    "expense_depreciation",
    "expense_direct_cost",
)


@tagged("post_install", "-at_install")
class TestLvClosingSmoke(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        if cls.company.chart_template != "lv":
            raise SkipTest("needs a company on the Latvian chart (lv)")
        cls.journal = cls.env["account.journal"].search(
            [("company_id", "=", cls.company.id), ("type", "=", "general")],
            limit=1,
        )
        cls.partner = cls.env["res.partner"].create({"name": "Smoke partner"})
        acc = {
            code: cls.env["account.account"].search(
                [("company_ids", "in", cls.company.id), ("code", "=", code)]
            )
            for code in ("6110", "6510", "7110", "2310", "5310", "2610", "3410")
        }
        cls.acc = acc
        # 2025: sales 1000, other income 50, expenses 400 -> profit 650.
        cls._post(date(2025, 3, 10), acc["2310"], acc["6110"], 1000.0)
        cls._post(date(2025, 6, 20), acc["2610"], acc["6510"], 50.0)
        cls._post(date(2025, 9, 5), acc["7110"], acc["5310"], 400.0)
        # 2026: outside the closed year, must stay untouched.
        cls._post(date(2026, 1, 12), acc["2310"], acc["6110"], 77.0)
        cls.template = cls.env["account.fiscalyear.closing.template"].create(
            {
                "name": "LV year closing",
                "chart_template": "lv",
                "move_config_ids": [
                    Command.create(
                        {
                            "name": "Profit and loss",
                            "code": "PL",
                            "sequence": 1,
                            "move_type": "loss_profit",
                            "closing_type_default": "balance",
                            "mapping_ids": [
                                Command.create(
                                    {"src_accounts": prefix, "dest_account": "3410"}
                                )
                                for prefix in ("6%", "7%", "8%")
                            ],
                        }
                    )
                ],
            }
        )

    @classmethod
    def _post(cls, move_date, debit_account, credit_account, amount):
        move = cls.env["account.move"].create(
            {
                "move_type": "entry",
                "date": move_date,
                "journal_id": cls.journal.id,
                "line_ids": [
                    Command.create(
                        {
                            "account_id": debit_account.id,
                            "debit": amount,
                            "partner_id": cls.partner.id,
                        }
                    ),
                    Command.create(
                        {
                            "account_id": credit_account.id,
                            "credit": amount,
                            "partner_id": cls.partner.id,
                        }
                    ),
                ],
            }
        )
        move.action_post()
        return move

    def _balances(self, date_from, date_to, domain):
        """{account id: balance} of posted lines of the company."""
        groups = self.env["account.move.line"]._read_group(
            [
                ("company_id", "=", self.company.id),
                ("parent_state", "=", "posted"),
                ("date", ">=", date_from),
                ("date", "<=", date_to),
                *domain,
            ],
            groupby=["account_id"],
            aggregates=["balance:sum"],
        )
        return {account.id: round(balance, 2) for account, balance in groups}

    def _pl(self, date_from, date_to):
        return self._balances(
            date_from, date_to, [("account_id.account_type", "in", PL_TYPES)]
        )

    def test_closing_moves_pl_to_result(self):
        year_start, year_end = date(2025, 1, 1), date(2025, 12, 31)
        pl_before = self._pl(year_start, year_end)
        result_before = self._balances(
            year_start, year_end, [("account_id", "=", self.acc["3410"].id)]
        ).get(self.acc["3410"].id, 0.0)
        # The expectation is read from the data, not from the closing logic.
        self.assertEqual(
            pl_before,
            {
                self.acc["6110"].id: -1000.0,
                self.acc["6510"].id: -50.0,
                self.acc["7110"].id: 400.0,
            },
        )
        pl_total = sum(pl_before.values())
        next_year_before = self._pl(date(2026, 1, 1), date(2026, 12, 31))

        form = Form(self.env["account.fiscalyear.closing"])
        form.year = 2025
        form.closing_template_id = self.template
        closing = form.save()
        self.assertEqual((closing.date_start, closing.date_end), (year_start, year_end))
        self.assertIs(closing.button_calculate(), True)
        closing.button_post()
        self.assertEqual(closing.state, "posted")

        move = closing.move_config_ids.move_id
        self.assertEqual(len(move), 1)
        self.assertEqual((move.state, move.date), ("posted", year_end))
        # Every P&L account of the year is at zero after the closing entry.
        self.assertTrue(all(v == 0 for v in self._pl(year_start, year_end).values()))
        # The result account received the whole P&L of the year.
        result_after = self._balances(
            year_start, year_end, [("account_id", "=", self.acc["3410"].id)]
        )[self.acc["3410"].id]
        self.assertEqual(round(result_after - result_before, 2), pl_total)
        # The next year is not touched.
        self.assertEqual(self._pl(date(2026, 1, 1), date(2026, 12, 31)), next_year_before)
