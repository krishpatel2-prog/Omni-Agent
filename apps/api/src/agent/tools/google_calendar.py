import os
from pydantic import BaseModel, Field
from typing import Optional
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from .base import BaseTool

class SingleEvent(BaseModel):
    event_title: str = Field(..., description="The title of the calendar event.")
    start_time: str = Field(..., description="Start time of the event in ISO 8601 format (e.g., '2023-10-27T10:00:00-07:00').")
    end_time: str = Field(..., description="End time of the event in ISO 8601 format.")
    description: Optional[str] = Field(None, description="Detailed description or itinerary notes for the event.")
    location: Optional[str] = Field(None, description="Physical location or address for the event.")

class GoogleCalendarInput(BaseModel):
    events: list[SingleEvent] = Field(..., description="A list of events to add to the calendar.")
    
class GoogleCalendarTool(BaseTool):
    name = "google_calendar"
    description = (
        "Add one or more events (like an itinerary or study schedule) to the user's primary Google Calendar. "
        "Requires the user to have generated a token.json file first. "
        "This tool automatically prompts the user for approval before inserting the events."
    )
    input_schema = GoogleCalendarInput
    requires_approval = True

    async def execute(self, events: list[dict]) -> dict:
        from src.api.integrations import get_stored_google_oauth
        from src.config import get_settings

        settings = get_settings()
        stored = await get_stored_google_oauth()

        creds = None
        if stored and stored.get("refresh_token") and settings.GMAIL_CLIENT_ID and settings.GMAIL_CLIENT_SECRET:
            creds = Credentials(
                token=None,
                refresh_token=stored["refresh_token"],
                token_uri="https://oauth2.googleapis.com/token",
                client_id=settings.GMAIL_CLIENT_ID,
                client_secret=settings.GMAIL_CLIENT_SECRET,
                scopes=["https://www.googleapis.com/auth/calendar.events"],
            )
        else:
            # Fallback to local token.json file if no OAuth account is connected in UI
            base_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
            token_path = os.path.join(base_dir, "token.json")
            if not os.path.exists(token_path):
                raise FileNotFoundError(
                    "No Google account is connected for Calendar. Please connect your Google account in the Agents tab."
                )
            creds = Credentials.from_authorized_user_file(
                token_path, ["https://www.googleapis.com/auth/calendar.events"]
            )

        try:
            service = build('calendar', 'v3', credentials=creds)

            created_links = []
            for event_data in events:
                start_time = event_data['start_time']
                end_time = event_data['end_time']
                
                start_key = 'date' if len(start_time) <= 10 else 'dateTime'
                end_key = 'date' if len(end_time) <= 10 else 'dateTime'
                
                event = {
                    'summary': event_data['event_title'],
                    'start': {
                        start_key: start_time,
                    },
                    'end': {
                        end_key: end_time,
                    },
                }
                if event_data.get('description'):
                    event['description'] = event_data['description']
                if event_data.get('location'):
                    event['location'] = event_data['location']

                created_event = service.events().insert(calendarId='primary', body=event).execute()
                created_links.append(created_event.get('htmlLink'))
            
            return {
                "success": True,
                "message": f"{len(events)} events created successfully.",
                "event_links": created_links
            }

        except HttpError as error:
            raise RuntimeError(f"An error occurred connecting to Google Calendar: {error}")
        except Exception as e:
            raise RuntimeError(f"Failed to create Google Calendar event: {str(e)}")
