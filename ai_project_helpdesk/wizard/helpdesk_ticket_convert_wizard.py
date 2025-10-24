# Part of Odoo. See LICENSE file for full copyright and licensing details.

import json
import logging
from datetime import datetime

from odoo import fields, models, _
from odoo.exceptions import UserError
from odoo.tools import html2plaintext
from odoo.addons.ai.utils.llm_api_service import LLMApiService
from odoo.addons.helpdesk.models.helpdesk_ticket import TICKET_PRIORITY

_logger = logging.getLogger(__name__)


def make_exec_tool(func):
    def wrapper(arguments):
        result, error = None, None
        try:
            result = func(arguments)
        except Exception as e:
            error = e
        return result, error
    return wrapper


class HelpdeskTicketConvertWizard(models.TransientModel):
    _inherit = 'helpdesk.ticket.convert.wizard'

    user_id = fields.Many2one('res.users', string='Assigned to')
    date_deadline = fields.Datetime(string='Deadline')
    priority = fields.Selection(TICKET_PRIORITY, string='Priority', default='0')

    def _tool_get_ticket_sla_info(self, ticket_id):
        ticket = self.env['helpdesk.ticket'].browse(ticket_id)
        if not ticket.exists():
            raise ValueError("Ticket not found")

        return {
            "has_sla": bool(ticket.sla_ids),
            "sla_deadline": ticket.sla_deadline.isoformat() if ticket.sla_deadline else None,
            "priority": ticket.priority,
        }

    def _tool_get_project_users_workload(self, project_id):
        project = self.env['project.project'].browse(project_id)
        if not project.exists():
            raise ValueError("Project not found")

        # Get all users who can be assigned to tasks in this project
        users = self.env['res.users'].search([
            ('group_ids', 'in', self.env.ref('project.group_project_user').id),
            ('active', '=', True)
        ])

        result = []
        for user in users:
            # Count open tasks assigned to this user in this project
            task_count = self.env['project.task'].search_count([
                ('project_id', '=', project_id),
                ('user_ids', 'in', user.id),
                ('state', 'not in', ['1_done', '1_canceled'])
            ])

            result.append({
                "user_id": user.id,
                "name": user.name,
                "open_tasks": task_count,
            })

        return result

    def action_auto_assign_project(self):
        # Get the ticket being converted
        tickets = self._get_tickets_to_convert()
        if not tickets:
            raise UserError(_("No ticket found to convert."))

        ticket = tickets[0]  # We process one ticket at a time

        # Get available projects
        projects = self.env['project.project'].search([
            ('is_template', '=', False),
            ('active', '=', True)
        ])

        if not projects:
            raise UserError(_("No active projects found."))

        # Build pipe-separated project list (using | to avoid issues with commas in names/descriptions)
        project_table = "ID|Name|Description\n"
        for project in projects:
            # Clean and truncate description
            desc = ""
            if project.description:
                desc = html2plaintext(project.description).strip().replace('\n', ' ')
            if not desc:
                desc = "No description available"
            # Escape pipe characters if any exist
            name = project.name.replace('|', '/')
            desc = desc.replace('|', '/')
            project_table += f'{project.id}|{name}|{desc}\n'

        # Prepare ticket information
        ticket_subject = ticket.name or "No subject"
        ticket_description = ""
        if ticket.description:
            ticket_description = html2plaintext(ticket.description).strip()

        ticket_tags = ", ".join(ticket.tag_ids.mapped('name')) if ticket.tag_ids else "No tags"

        # Prepare system and user prompts
        system_prompt = """You are an AI assistant helping to convert support tickets into well-configured project tasks.
You have access to tools that provide real-time information about SLAs, deadlines, and team workload.

AVAILABLE TOOLS:
You have access to these tools to help make optimal decisions:
1. get_ticket_sla_info(ticket_id) - Returns SLA deadline and priority for the ticket
2. get_project_users_workload(project_id) - Returns user availability and task counts for a project

YOUR WORKFLOW:
1. First, analyze the ticket content to select the most appropriate project
2. Then, use the available tools to gather additional information:
   - Call 'get_ticket_sla_info' to check if the ticket has SLA requirements
   - Call 'get_project_users_workload' with the selected project_id to find the best assignee
3. Make optimal decisions based on the tool results

DECISION PRIORITIES (in order):
1. SLA compliance - if SLA exists, use its deadline and priority
2. Workload balance - assign to the least busy available person
3. Project fit - ensure the project matches the ticket content

Your response should provide all required fields with clear reasoning."""

        user_prompt = f"""Convert this helpdesk ticket to a project task with optimal settings:

TICKET INFORMATION:
- Ticket ID: {ticket.id}
- Subject: {ticket_subject}
- Description: {ticket_description}
- Tags: {ticket_tags}
- Current Priority: {ticket.priority}

AVAILABLE PROJECTS (pipe-separated table):
{project_table}

Analyze the ticket content and select the project ID that best matches the ticket's topic and requirements.
Consider:
1. Subject matter alignment
2. Technical domain match
3. Tag relevance

Return the project ID of the best match, and other required info, with your reasoning and confidence level."""

        # Define response schema for structured output
        response_schema = {
            "type": "object",
            "properties": {
                "project_id": {
                    "type": "integer",
                    "description": "The ID of the selected project"
                },
                "user_id": {
                    "type": "integer",
                    "description": "The ID of the assigned user (0 if none suitable)"
                },
                "deadline": {
                    "type": ["string", "null"],
                    "description": "The task deadline in ISO format (null if no SLA)"
                },
                "priority": {
                    "type": "string",
                    "enum": ["0", "1", "2", "3"],
                    "description": "Task priority (0=Low, 1=Medium, 2=High, 3=Urgent)"
                },
                "reasoning": {
                    "type": "string",
                    "description": "Brief explanation of all decisions"
                },
                "confidence": {
                    "type": "number",
                    "minimum": 0,
                    "maximum": 1,
                    "description": "Confidence level of the project match (0-1)"
                }
            },
            "required": ["project_id", "user_id", "deadline", "priority", "reasoning", "confidence"],
            "additionalProperties": False
        }

        # Define tools for the LLM
        tools = {
            "get_ticket_sla_info": (
                "Get SLA deadline and priority information for a helpdesk ticket",
                False,  # don't allow end message in this tool
                make_exec_tool(lambda arguments: self._tool_get_ticket_sla_info(arguments['ticket_id'])),
                {
                    "type": "object",
                    "properties": {
                        "ticket_id": {
                            "type": "integer",
                            "description": "The ID of the helpdesk ticket"
                        }
                    },
                    "required": ["ticket_id"],
                    "additionalProperties": False
                }
            ),
            "get_project_users_workload": (
                "Get the workload and availability of users for a project",
                False,
                make_exec_tool(lambda arguments: self._tool_get_project_users_workload(arguments['project_id'])),
                {
                    "type": "object",
                    "properties": {
                        "project_id": {
                            "type": "integer",
                            "description": "The ID of the project to analyze"
                        }
                    },
                    "required": ["project_id"],
                    "additionalProperties": False
                }
            ),
        }

        # Initialize LLM service
        llm_service = LLMApiService(self.env)

        # Make the LLM request
        response = llm_service.request_llm(
            llm_model='gpt-4o',
            system_prompts=[system_prompt],
            user_prompts=[user_prompt],
            tools=tools,
            schema=response_schema,
        )

        # Parse the response
        if response:
            result = json.loads(response[-1])

            # Validate the project ID exists
            selected_project = projects.filtered(lambda p: p.id == result['project_id'])
            if not selected_project:
                raise UserError(_("AI suggested project ID %s which doesn't exist.", result['project_id']))

            # Update the wizard with the selected project
            self.project_id = selected_project

            # Set user if suggested
            if user_id := result.get('user_id'):
                suggested_user = self.env['res.users'].browse(user_id)
                if suggested_user.exists():
                    self.user_id = suggested_user

            # Set deadline if provided
            if deadline := result.get('deadline'):
                try:
                    self.date_deadline = datetime.fromisoformat(deadline.replace('Z', '+00:00'))
                except (ValueError, TypeError) as e:
                    _logger.warning("Failed to parse deadline: %s", e)

            # Set priority
            if priority := result.get('priority'):
                self.priority = priority

            # Build detailed notification message
            message_parts = [
                _("Project: %s", selected_project.name),
                _("Confidence: %d%%", int(result.get('confidence', 0) * 100))
            ]

            if self.user_id:
                message_parts.append(_("Assigned to: %s", self.user_id.name))
            if self.date_deadline:
                message_parts.append(_("Deadline: %s", fields.Datetime.to_string(self.date_deadline)))
            if self.priority:
                priority_labels = dict(TICKET_PRIORITY)
                message_parts.append(_("Priority: %s", priority_labels.get(self.priority, self.priority)))

            # Show notification and refresh the wizard form
            notification = {
                'type': 'ir.actions.client',
                'tag': 'display_notification',
                'params': {
                    'type': 'success',
                    'title': _('Task Configuration Auto-Assigned'),
                    'message': '\n'.join(message_parts),
                    'sticky': True,
                    'next': {
                        'type': 'ir.actions.act_window',
                        'name': _('Convert to Task'),
                        'res_model': 'helpdesk.ticket.convert.wizard',
                        'res_id': self.id,
                        'views': [(False, 'form')],
                        'target': 'new',
                        'context': self.env.context,
                    }
                }
            }
            return notification

    def _get_task_values(self, ticket):
        values = super()._get_task_values(ticket)

        # Add AI-populated fields if they exist
        if self.user_id:
            values['user_ids'] = [fields.Command.set([self.user_id.id])]
        if self.date_deadline:
            values['date_deadline'] = self.date_deadline
        if self.priority:
            values['priority'] = self.priority

        return values
