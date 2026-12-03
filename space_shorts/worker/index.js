const DIRECTOR = '@cf/google/gemma-4-26b-a4b-it';
const NARRATOR = '@cf/deepgram/aura-1';

export default {
  async fetch(request, env) {
    if (!env.SPACE_AI_KEY || request.headers.get('Authorization') !== `Bearer ${env.SPACE_AI_KEY}`) {
      return new Response('Unauthorized', { status: 401 });
    }
    const route = new URL(request.url).pathname;
    if (request.method !== 'POST' || !['/plan', '/voice'].includes(route)) {
      return new Response('Unknown operation', { status: 404 });
    }
    const body = await request.text();
    if (body.length > 7000) return new Response('Input too large', { status: 413 });
    try {
      const input = JSON.parse(body);
      if (route === '/voice') {
        if (typeof input.text !== 'string' || input.text.length < 20 || input.text.length > 240) {
          return new Response('Invalid narration segment', { status: 400 });
        }
        const audio = await env.AI.run(NARRATOR, { text: input.text, speaker: 'zeus', encoding: 'mp3' }, { returnRawResponse: true });
        if (!audio.ok) return new Response('Narration unavailable', { status: 503 });
        return new Response(audio.body, { headers: { 'Content-Type': 'audio/mpeg', 'Cache-Control': 'no-store' } });
      }
      const prompt = `Write a sourced space YouTube Short for VDstudio using only the facts below. Hook the viewer in the opening line with an intriguing question or clue. Build the story with evidence and end by answering the opening. For a mystery or search for extraterrestrial life, say what was measured and which ideas are still hypotheses. Distinguish visualizations, false color and direct observations. Never invent a claim or asset. Use plain English with ASCII punctuation and spell out scientific expressions. Return one JSON object containing title under 88 characters and exactly six scenes. Each scene has asset_id from the available assets, caption of 8 to 45 characters, and voice of 15 to 19 short words. Use as many distinct clip IDs as possible, up to six, and never repeat an ID in adjacent scenes. Match the visuals to the narration. Do not exceed 610 narration characters in total. No markdown.\n${JSON.stringify(input)}`;
      const response = await env.AI.run(DIRECTOR, {
        messages: [{ role: 'user', content: prompt }], max_completion_tokens: 850,
        response_format: { type: 'json_object' }, temperature: 0.35,
      });
      const output = response.choices?.[0]?.message?.content ?? response.response;
      if (typeof output !== 'string') throw new TypeError('Missing model output');
      const text = output.trim().replace(/^```(?:json)?\s*|\s*```$/gi, '');
      return Response.json(JSON.parse(text));
    } catch (error) {
      if (/quota|daily limit|neurons/i.test(String(error))) {
        return new Response('Workers AI quota reached', { status: 429 });
      }
      return new Response('Workers AI request failed', { status: 502 });
    }
  },
};
