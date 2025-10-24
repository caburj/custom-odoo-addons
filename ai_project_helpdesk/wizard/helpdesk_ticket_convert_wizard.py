# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import models


class HelpdeskTicketConvertWizard(models.TransientModel):
    _inherit = 'helpdesk.ticket.convert.wizard'

    def action_auto_assign_project(self):
        raise NotImplementedError("AI project assignment not implemented yet.")
