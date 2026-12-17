"""The parts of App.main's application that scripts and tests call or replace.

Importing this module builds the application. It does not start it, so no index is opened."""

from App.main import app


_module = app.state.question_answering

ask_use_case = _module.ask_use_case
current_retriever = _module.current_retriever
document_routes = _module.document_routes
gate = _module.gate
legal_answers = _module.legal_answers
options = _module.options
page_routes = _module.page_routes
query_planner = _module.query_planner
question_routes = _module.question_routes
request_tracer = _module.request_tracer
templates = _module.templates
terminology = _module.terminology
text_answers = _module.text_answers
