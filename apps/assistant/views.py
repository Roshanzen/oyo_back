from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework import status
from .services import handle_chat

class AssistantChatView(APIView):
    permission_classes = [AllowAny]

    def post(self, request):
        message = request.data.get('message', '')
        location = request.data.get('location')
        user = request.user if request.user and request.user.is_authenticated else None
        result = handle_chat(user, message, location)
        return Response({'success': True, 'data': result}, status=status.HTTP_200_OK)
