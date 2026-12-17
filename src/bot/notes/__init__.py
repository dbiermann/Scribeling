"""Session notes (epic SCRIB-E1): turn a session's transcript into structured
notes with GPT-6 Luna and save them in the campaign's folder.

Flow, run by pipeline.NotesPipeline after /stop:

    transcript_io  read <session>.txt and <session>.meta.json
    campaigns      load campaign.txt (bot.campaigns.load_campaign)
    generator      build the request, call the model, validate the reply
    client_openai  the only module that talks to OpenAI
    store          write notes/<session>.notes.json/.md and campaign.notes.txt
"""
