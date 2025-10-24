# Part of Odoo. See LICENSE file for full copyright and licensing details.

{
    'name': 'AI Project Helpdesk',
    'version': '1.0',
    'category': 'Services/Helpdesk',
    'summary': 'AI-powered project assignment for helpdesk tickets',
    'description': """
        This module adds AI capabilities to automatically suggest the most appropriate
        project when converting helpdesk tickets to tasks.
    """,
    'depends': ['ai', 'project_helpdesk'],
    'data': [
        'wizard/helpdesk_ticket_convert_wizard_views.xml',
    ],
    'auto_install': True,
    'author': 'Odoo S.A.',
    'license': 'OEEL-1',
}
