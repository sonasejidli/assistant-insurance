"""Routes that answer questions and search passages."""

from fastapi import APIRouter, Request, Response

from App.application.use_cases.ask_question import AskQuestion
from App.application.use_cases.search_documents import SearchDocuments
from App.presentation.errors import translates_errors
from App.presentation.http import client_request_id, indexed
from App.presentation.schemas import Question, ask_command, search_command, search_request


class QuestionRoutes:
    def __init__(self, ask_question: AskQuestion, search: SearchDocuments, *, default_limit: int):
        self.ask_question = ask_question
        self.search = search
        self.SearchRequest = search_request(default_limit)

    @translates_errors
    def ask(self, question: Question, request: Request):
        return self.ask_question(ask_command(question), indexed(request), client_request_id=client_request_id(request))

    @translates_errors
    def search_documents(self, query, request: Request):
        return self.search(search_command(query), indexed(request), client_request_id=client_request_id(request))

    def router(self) -> APIRouter:
        router = APIRouter()
        SearchRequest = self.SearchRequest

        @router.post("/search")
        def search_documents(query: SearchRequest, request: Request):
            return self.search_documents(query, request)

        @router.post("/ask", name="ask")
        def ask_http(question: Question, request: Request, response: Response):
            result = self.ask(question, request)
            if request_id := client_request_id(request):
                response.headers["X-Request-ID"] = request_id
            return result

        return router
