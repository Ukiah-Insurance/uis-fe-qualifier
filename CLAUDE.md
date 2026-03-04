# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

MA_Qualifier is a voice-based AI agent system built using LiveKit agents framework. This is a call center qualification system that handles inbound calls with multiple specialized agents for different stages of the conversation flow.

## Development Commands

### Running the Application
- `python3 qual_agent.py dev` - Start the worker in development mode
- `python3 qual_agent.py start` - Start the worker in production mode
- `python3 qual_agent.py console` - Start a new chat session
- `python3 qual_agent.py connect` - Connect to a specific room
- `python3 qual_agent.py download-files` - Download plugin dependency files

### Dependencies
- Install Python dependencies: `python3 -m pip install -r requirements.txt`
- Download plugin files: `python3 qual_agent.py download-files`

### Docker
- Build: `docker build -t ma_qualifier .`
- Run: `docker run ma_qualifier`
- The Dockerfile includes environment setup for OpenAI API key and non-root user

## Architecture

### Agent System
The application follows a multi-agent conversation flow architecture with the following key agents:

- **BaseAgent**: Abstract base class that all agents inherit from, handles core functionality like transfers and session management
- **InboundIntro**: Entry point agent that greets callers and determines language preference
- **LanguageConfirmationAgent**: Handles language confirmation and routing
- **SaveRecordingConsentCollector**: Collects consent for call recording
- **ContactNameCollector**: Collects contact information from callers
- **SupervisorAgent**: Handles escalations and supervisor transfers

### Core Components

- **SessionManager**: Orchestrates warm transfer session flow and manages agent state transitions
- **UserData**: Dataclass that maintains user state throughout the conversation
- **Business Hours Logic**: `is_within_business_hours()` function manages operational hours with timezone support

### Key Features

- **Warm Transfers**: SIP-based transfers to human supervisors with configurable phone numbers
- **Multi-language Support**: Language detection and confirmation system
- **Recording Consent**: GDPR-compliant recording consent collection
- **Business Hours**: Configurable working hours with timezone support
- **Vector Search**: Uses LlamaIndex for knowledge base integration with OpenAI embeddings

### Environment Configuration

Key environment variables:
- `OPENAI_API_KEY`: Required for LLM and embedding services
- `LIVEKIT_SIP_OUTBOUND_TRUNK`: SIP trunk configuration
- `LIVEKIT_SUPERVISOR_PHONE_NUMBER`: Supervisor escalation number
- `WORKING_HOURS_START/END`: Business hours configuration
- `WORKING_TIMEZONE`: Business timezone (default: US/Eastern)
- `ENVIRONMENT`: Development/production mode

### Audio and Media
- `hold_music.mp3`: Background audio for hold states
- Support for multiple TTS providers (Cartesia, ElevenLabs, Azure)
- STT with Deepgram integration
- Noise cancellation capabilities

### Logging and Monitoring
- Comprehensive logging system with metrics collection
- Call flow tracking through agent transitions
- Error handling with graceful fallbacks