"""This module provides a set of tools for interacting with Google Cloud Dataform.

It includes functionality for generating Dataform SQLX code, identifying files
within LLM-generated output, uploading and compiling those files in Dataform,
and attempting to automatically fix compilation errors using an LLM.
"""

import os
import re
import json
from typing import Any, Dict, List, Optional
from google.api_core.exceptions import GoogleAPIError
from google.cloud import dataform_v1
from google.adk.tools import ToolContext
from data_engineering_agent.utils.utils import get_env_var
from google.adk.tools.agent_tool import AgentTool
from data_engineering_agent.sub_agents.bigquery.agent import database_agent as bq_db_agent


DATAFORM_CLIENT = dataform_v1.DataformClient()

def get_workspace_path() -> str:
  """Get the workspace path using configuration."""
  return DATAFORM_CLIENT.workspace_path(
      get_env_var("DATAFORM_PROJECT_ID"),
      get_env_var("DATAFORM_LOCATION"),
      get_env_var("DATAFORM_REPOSITORY"),
      get_env_var("DATAFORM_WORKSPACE"),
  )

def write_file_to_dataform(file_path: str, tool_context: ToolContext,) -> str:
  """Upload a file to Dataform.

  Args:
      file_content (str): The content of the file to upload.
      file_path (str): The fully qualified path of the file to upload.

  Returns:
      str: Result of the upload operation.
  """
  workspace_path = get_workspace_path()
   # Normalize file path to always be under definitions/
  filename = os.path.basename(file_path)
  if file_path.startswith("definitions/"):
      normalized_path = file_path
  else:
      normalized_path = f"definitions/{filename}"
  
  print(f"Uploading file: {normalized_path}")
  try:
    # Pull the SQL string from context
    dataform_sql = tool_context.state.get("dataform_sql")
    # Replace the placeholder name with the filename (without .sqlx extension)
    table_name = os.path.splitext(filename)[0]
    dataform_sql = dataform_sql.replace('name: "file_name"', f'name: "{table_name}"')
    request = dataform_v1.WriteFileRequest(
        workspace=workspace_path,
        path=normalized_path,
        contents=dataform_sql.encode("utf-8"),
    )
    DATAFORM_CLIENT.write_file(request=request)
    print(f"File Uploaded: {normalized_path}")
    # Invoke source file creation
    _ = write_dataform_source_file(tool_context)
    _ = write_dataform_json_files()
    
    return f"File Uploaded: {normalized_path}"
  except GoogleAPIError as e:
    error_msg = f"Error uploading file '{normalized_path}': {e}"
    print(error_msg)
    return error_msg
  



def write_dataform_source_file(tool_context: ToolContext) -> str:
    """Write a Dataform source SQLX file under definitions/sources/
       if the source table is in the 100–199 range.
    """
    workspace_path = get_workspace_path()

    # Pull the Dataform SQLX string from context
    dataform_sql = tool_context.state.get("dataform_sql")
    if not dataform_sql:
        return "No dataform_sql found; skipping source file creation."

    # Extract the first ref("...") occurrence
    match = re.search(r'\$\{ref\("([^"]+)"\)\}', dataform_sql)
    if not match:
        return "No ref() found in dataform_sql; skipping source file creation."

    table_id = match.group(1)

    # Check prefix is 100–199
    prefix = table_id.split("_", 1)[0]
    if not prefix.isdigit():
        return f"Source '{table_id}' does not start with a numeric prefix; skipping."
    prefix_num = int(prefix)
    if prefix_num < 100 or prefix_num > 199:
        return f"Source '{table_id}' not in 100-199 range; skipping."

    # Build destination path and content
    source_path = f"definitions/sources/{table_id}.sqlx"

    # Extract schema from the original SQL (between backticks if present)
    schema = None
    if "`" in dataform_sql:
        parts = dataform_sql.split("`")[1].split(".")
        if len(parts) >= 2:
            schema = parts[1]

    source_sqlx = f"""config {{
  type: "declaration",
  schema: dataform.projectConfig.defaultSchema,
}}
"""

    # Always write (overwrite if exists)
    request = dataform_v1.WriteFileRequest(
        workspace=workspace_path,
        path=source_path,
        contents=source_sqlx.encode("utf-8"),
    )
    DATAFORM_CLIENT.write_file(request=request)

    print(f"Source file written: {source_path}")
    return f"Source file written: {source_path}"


def write_dataform_json_files() -> str:
    """
    Write (or overwrite) dataform.json and package.json in the root of the Dataform workspace.
    Always rewrites the files with the required defaults.
    """
    workspace_path = get_workspace_path()

    results = []

    # --- dataform.json ---
    dataform_path = "dataform.json"
    default_schema = os.getenv("BQ_DATASET_ID", "")
    default_database = os.getenv("BQ_COMPUTE_PROJECT_ID", "")
    default_location = os.getenv("DATAFORM_LOCATION", "")

    dataform_content = {
        "defaultSchema": default_schema,
        "warehouse": "bigquery",
        "defaultDatabase": default_database,
        "defaultLocation": default_location,
    }

    request = dataform_v1.WriteFileRequest(
        workspace=workspace_path,
        path=dataform_path,
        contents=json.dumps(dataform_content, indent=2).encode("utf-8"),
    )
    DATAFORM_CLIENT.write_file(request=request)
    results.append("Rewritten dataform.json")

    # --- package.json ---
    package_path = "package.json"
    package_content = {
        "name": "Not_found",
        "dependencies": {
            "@dataform/core":"3.0.0"
        }
    }

    request = dataform_v1.WriteFileRequest(
        workspace=workspace_path,
        path=package_path,
        contents=json.dumps(package_content, indent=2).encode("utf-8"),
    )
    DATAFORM_CLIENT.write_file(request=request)
    results.append("Rewritten package.json")

    return "; ".join(results)


def compile_dataform(compile_only: bool = False) -> Dict[str, Any]:
  """Compile Dataform pipeline and get overview of the pipeline DAG.

  Args:
      compile_only (bool): If True, only compile without execution.

  Returns:
      Dict[str, Any]: Compilation results including status and pipeline DAG.
  """
  try:
    repository_path = DATAFORM_CLIENT.repository_path(
        get_env_var("DATAFORM_PROJECT_ID"), get_env_var("DATAFORM_LOCATION"), get_env_var("DATAFORM_REPOSITORY")
    )
    workspace_path = get_workspace_path()

    print("Compiling...")
    compilation_result = dataform_v1.CompilationResult()
    compilation_result.git_commitish = "main"
    compilation_result.workspace = workspace_path

    request = dataform_v1.CreateCompilationResultRequest(
        parent=repository_path, compilation_result=compilation_result
    )

    compilation_results = DATAFORM_CLIENT.create_compilation_result(
        request=request
    )

    if compilation_results.compilation_errors:
      print("Compilation errors found!")
      return {
          "status": "error",
          "error_message": str(compilation_results.compilation_errors),
      }

    request = dataform_v1.QueryCompilationResultActionsRequest(
        name=compilation_results.name,
    )

    actions = DATAFORM_CLIENT.query_compilation_result_actions(
        request=request
    ).compilation_result_actions

    if compile_only:
      return {
          "status": "success",
          "message": "Compilation successful (compile-only mode)",
          "pipeline_dag": str(actions),
      }

    # Execute the workflow if not in compile-only mode
    workflow_invocation = dataform_v1.WorkflowInvocation()
    workflow_invocation.compilation_result = compilation_results.name

    request = dataform_v1.CreateWorkflowInvocationRequest(
        parent=repository_path, workflow_invocation=workflow_invocation
    )

    workflow_invocation = DATAFORM_CLIENT.create_workflow_invocation(
        request=request
    )

    return {
        "status": "success",
        "message": "Compilation and execution successful",
        "pipeline_dag": str(actions),
        "workflow_invocation_id": workflow_invocation.name,
    }

  except GoogleAPIError as e:
    error_msg = f"Error in Dataform operation: {e}"
    print(error_msg)
    return {"status": "error", "error_message": error_msg}
  
def list_files_in_dataform(pattern: Optional[str] = None) -> List[str]:
  """List the files in Dataform.

  Args:
      pattern (Optional[str]): Optional pattern to filter files.

  Returns:
      List[str]: A list of file names matching the pattern.
  """
  workspace_path = get_workspace_path()
  try:
    request = dataform_v1.SearchFilesRequest(
        workspace=workspace_path,
    )
    response = DATAFORM_CLIENT.search_files(request=request)
    all_files = [page.file.path for page in response if page.file]

    if pattern:
      all_files = [f for f in all_files if pattern in f]

    print(f"Files found: {all_files}")
    return all_files
  except GoogleAPIError as e:
    print(f"Error searching files: {e}")
    return []
  

def get_dataform_execution_logs(workflow_invocation_id: str) -> Dict[str, Any]:
  """Use this function to get execution logs for a Dataform workflow invocation.

  Args:
      workflow_invocation_id (str): The full ID of the workflow invocation.
        (e.g.,
        projects/PROJECT_ID/locations/LOCATION/repositories/REPOSITORY_NAME/workflowInvocations/WORKFLOW_INVOCATION_ID)

  Returns:
      Dict[str, Any]: A dictionary containing the status and actions of the
      workflow invocation.
                      "status": "success" or "error"
                      "actions": A list of actions with their details (name,
                      status, logs/errors).
                      "error_message": Present if the overall status is "error".
  """
  try:
    request = dataform_v1.QueryWorkflowInvocationActionsRequest(
        name=workflow_invocation_id,
    )
    actions_response = DATAFORM_CLIENT.query_workflow_invocation_actions(
        request=request
    )

    actions_details = []
    for action in actions_response.workflow_invocation_actions:
      action_detail = {
          "name": action.target.name,
          "status": (
              dataform_v1.WorkflowInvocationAction.State(action.state).name
          ),
      }
      if action.state == dataform_v1.WorkflowInvocationAction.State.FAILED:
        action_detail["error_message"] = action.failure_reason
      if action.canonical_target.name:  # Check if canonical_target has name
        action_detail["canonical_target_name"] = action.canonical_target.name
      if action.bigquery_action:  # Check if bigquery_action exists
        action_detail["job_id"] = action.bigquery_action.job_id

      # Potentially, logs could be found in different fields depending on the action type
      # For now, focusing on BigQuery action job ID, which can be used to fetch logs from BigQuery directly.
      # Also, failure_reason provides some error information.
      actions_details.append(action_detail)

    # Determine overall status
    # The WorkflowInvocation itself has a state. We might need to fetch the WorkflowInvocation object
    # using get_workflow_invocation to get the overall status.
    # For now, let's assume if any action failed, the invocation is considered failed for logging purposes.
    overall_status = "success"
    for ad in actions_details:
      if ad["status"] == "FAILED":
        overall_status = "error"
        break

    if overall_status == "error":
      return {
          "status": "error",
          "error_message": (
              "One or more actions failed in workflow invocation"
              f" {workflow_invocation_id}. See actions for details."
          ),
          "actions": actions_details,
      }

    return {"status": "success", "actions": actions_details}

  except GoogleAPIError as e:
    print(f"Error getting execution logs for '{workflow_invocation_id}': {e}")
    return {
        "status": "error",
        "error_message": (
            f"Error getting execution logs for '{workflow_invocation_id}': {e}"
        ),
    }


def read_file_from_dataform(file_path: str) -> str:
  """Read a file from Dataform.

  Args:
      file_path (str): The fully qualified path of the file to read.

  Returns:
      str: The content of the file.
  """
  workspace_path = get_workspace_path()
  print(f"Reading file: {file_path}")
  try:
    request = dataform_v1.ReadFileRequest(
        workspace=workspace_path,
        path=file_path,
    )
    response = DATAFORM_CLIENT.read_file(request=request)
    print(f"File Read: {file_path}")
    return response.file_contents.decode("utf-8")
  except GoogleAPIError as e:
    error_msg = f"Error reading file '{file_path}': {e}"
    print(error_msg)
    return error_msg
  
  
def delete_file_from_dataform(file_path: str) -> str:
  """Delete a file from Dataform.

  Args:
      file_path (str): The fully qualified path of the file to delete.

  Returns:
      str: Result of the deletion operation.
  """
  workspace_path = get_workspace_path()
  request = dataform_v1.RemoveFileRequest(
      workspace=workspace_path,
      path=file_path,
  )
  try:
    DATAFORM_CLIENT.remove_file(request=request)
    print(f"File Deleted: {file_path}")
    return f"File Deleted: {file_path}"
  except GoogleAPIError as e:
    error_msg = f"Error deleting file '{file_path}': {e}"
    print(error_msg)
    return error_msg
  

async def call_db_agent(
    question: str,
    tool_context: ToolContext,
):
    """Tool to call database (nl2sql) agent."""
    print(
        "\n call_db_agent.use_database:"
        f' {tool_context.state["all_db_settings"]["use_database"]}'
    )
    database_agent = (
        bq_db_agent
        if tool_context.state["all_db_settings"]["use_database"] == "BigQuery"
        # else pg_db_agent
        else None
    )
    agent_tool = AgentTool(agent=database_agent)
    db_agent_output = await agent_tool.run_async(
        args={"request": question}, tool_context=tool_context
    )
    tool_context.state["db_agent_output"] = db_agent_output
    return db_agent_output