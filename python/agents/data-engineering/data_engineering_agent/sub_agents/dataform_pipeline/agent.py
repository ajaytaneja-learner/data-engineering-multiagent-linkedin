"""Dataform Agent V2: Writing, Reading, Compiling Dataform Files and Retrieving Execution Error Logs."""
import os
from google.adk.agents import Agent
from google.adk.tools import ToolContext
from google.adk.tools.bigquery import BigQueryToolset
from google.adk.tools.agent_tool import AgentTool
from google.adk.tools.bigquery.config import BigQueryToolConfig, WriteMode
from google.adk.agents.callback_context import CallbackContext


from .prompts import return_instructions_dataform
from .tools import (list_files_in_dataform, call_db_agent, write_file_to_dataform, 
                    compile_dataform, get_dataform_execution_logs)


from data_engineering_agent.sub_agents.bigquery.agent import database_agent as bq_db_agent
from data_engineering_agent.sub_agents.bigquery.tools import (
    get_database_settings as get_bq_database_settings,
)


# BigQuery built-in tools in ADK
# https://google.github.io/adk-docs/tools/built-in-tools/#bigquery
ADK_BUILTIN_BQ_EXECUTE_SQL_TOOL = "execute_sql"


def setup_before_agent_call(callback_context: CallbackContext):
    """Setup the agent."""

    # setting up database settings in session.state
    if "database_settings" not in callback_context.state:
        db_settings = dict()
        db_settings["use_database"] = "BigQuery"
        callback_context.state["all_db_settings"] = db_settings

    # setting up schema in instruction
    if callback_context.state["all_db_settings"]["use_database"] == "BigQuery":
        callback_context.state["database_settings"] = get_bq_database_settings()
        schema = callback_context.state["database_settings"]["bq_schema_and_samples"]

        callback_context._invocation_context.agent.instruction = (
            return_instructions_dataform()
            + f"""

   </BQML Reference for this query>
    
    <The BigQuery schema of the relevant data with a few sample rows>
    {schema}
    </The BigQuery schema of the relevant data with a few sample rows>
    """
        )


bigquery_tool_filter = [ADK_BUILTIN_BQ_EXECUTE_SQL_TOOL]
bigquery_tool_config = BigQueryToolConfig(
    write_mode=WriteMode.ALLOWED, # to be able to execute CREATE MODEL statement
    max_query_result_rows=80
)
bq_execute_sql = BigQueryToolset(
    tool_filter=bigquery_tool_filter,
    bigquery_tool_config=bigquery_tool_config
)

root_agent = Agent(
    model=os.getenv("DATAFORM_AGENT_MODEL"),
    name="dataform_pipeline_agent",
    instruction=return_instructions_dataform(),
    before_agent_callback=setup_before_agent_call,
    tools=[list_files_in_dataform, call_db_agent, write_file_to_dataform, compile_dataform, get_dataform_execution_logs, call_db_agent],
)


