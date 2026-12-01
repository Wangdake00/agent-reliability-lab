package dev.langchain4j.example.aiservice;

import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RestController;

import java.util.Map;

/**
 * Evaluation adapter endpoint for AgentLab (https://github.com/.../AgentLab).
 *
 * The platform's HTTP mode POSTs {"query": "..."} and reads the answer from
 * the "answer" key of the JSON response. The original example only exposes
 * GET /assistant?message=... returning plain text, which does not fit that
 * contract — this adapter is a thin shim over the same {@link Assistant},
 * not new business logic.
 */
@RestController
public class EvalChatController {

    private final Assistant assistant;

    public EvalChatController(Assistant assistant) {
        this.assistant = assistant;
    }

    @PostMapping("/chat")
    public Map<String, String> chat(@RequestBody Map<String, String> body) {
        String query = body.getOrDefault("query", "");
        try {
            return Map.of("answer", assistant.chat(query));
        } catch (Exception e) {
            // Let the failure surface as a distinguishable answer so the
            // evaluation platform can score it — do not silently 500.
            return Map.of("answer", "error: " + e.getClass().getSimpleName());
        }
    }
}
