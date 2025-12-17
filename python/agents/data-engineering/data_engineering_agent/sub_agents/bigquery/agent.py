"""Database Agent: get data from database (BigQuery) using NL2SQL."""

import os

from typing import Any, Dict, Optional

from google.adk.agents import Agent
from google.adk.agents.callback_context import CallbackContext
from google.adk.tools import BaseTool, ToolContext
from google.adk.tools.bigquery import BigQueryToolset
from google.adk.tools.bigquery.config import BigQueryToolConfig, WriteMode
from google.genai import types

from . import tools
from .chase_sql import chase_db_tools
from .prompts import return_instructions_bigquery

NL2SQL_METHOD = os.getenv("NL2SQL_METHOD", "BASELINE")

# BigQuery built-in tools in ADK
# https://google.github.io/adk-docs/tools/built-in-tools/#bigquery
ADK_BUILTIN_BQ_EXECUTE_SQL_TOOL = "execute_sql"


def setup_before_agent_call(callback_context: CallbackContext) -> None:
    """Setup the agent."""

    if "database_settings" not in callback_context.state:
        callback_context.state["database_settings"] = \
            tools.get_database_settings()


def store_results_in_context(
    tool: BaseTool, args: Dict[str, Any], tool_context: ToolContext, tool_response: Dict
) -> Optional[Dict]:

  # We are setting a state for the data science agent to be able to use the sql
  # query results as context 
  if tool.name == ADK_BUILTIN_BQ_EXECUTE_SQL_TOOL:
    if tool_response["status"] == "SUCCESS":
        tool_context.state["executed_sql"] = tool_context.state["sql_query"]
        tool_context.state["query_result"] = tool_response["rows"]

  return None


bigquery_tool_filter = [ADK_BUILTIN_BQ_EXECUTE_SQL_TOOL]
bigquery_tool_config = BigQueryToolConfig(
    write_mode=WriteMode.BLOCKED,
    max_query_result_rows=80
)
bigquery_toolset = BigQueryToolset(
    tool_filter=bigquery_tool_filter,
    bigquery_tool_config=bigquery_tool_config
)


# Decide which NL2SQL tool to use based on environment variable
if NL2SQL_METHOD == "CHASE":
    nl2sql_tool = chase_db_tools.initial_bq_nl2sql
else:
    nl2sql_tool = tools.initial_bq_nl2sql

# Define the list of tools available to the agent
agent_tools = [
    nl2sql_tool,       # Natural language → SQL generator
    bigquery_toolset,  # Executes SQL against BigQuery
]

# Instantiate the BigQuery database agent
database_agent = Agent(
    model=os.getenv("BIGQUERY_AGENT_MODEL"),
    name="database_agent",
    instruction=return_instructions_bigquery(),
    tools=agent_tools,
    before_agent_callback=setup_before_agent_call,
    after_tool_callback=store_results_in_context,
    generate_content_config=types.GenerateContentConfig(temperature=0.01),
)

