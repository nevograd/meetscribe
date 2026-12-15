import AVFoundation
import AppKit
import MeetscribeCore
import SwiftUI

/// Данные окна «Что это за слово?»: слова встречи, в которых программа не уверена, фрагменты, где они звучат,
/// и ответы владельца (исправить по глоссарию, оставить как обычное слово, пропустить).
@MainActor
final class WordsModel: NSObject, ObservableObject, AVAudioPlayerDelegate {
    let session: String
    private let config: EngineConfig
    private let onChanged: () -> Void

    @Published var loading = true
    @Published var error: String?
    @Published var questions: [WordQuestion] = []
    @Published var terms: [String] = []
    @Published var typed: [String: String] = [:]
    @Published var busy: Set<String> = []
    @Published var rowErrors: [String: String] = [:]
    @Published var notes: [String] = []
    @Published var playing: String?
    @Published var txtPath: String?
    @Published var glossaryPath: String?
    @Published var glossaryError: String?
    private var player: AVAudioPlayer?

    init(config: EngineConfig, session: String, onChanged: @escaping () -> Void) {
        self.config = config
        self.session = session
        self.onChanged = onChanged
    }

    func load() {
        loading = true
        error = nil
        EngineCLI.async(config, ["words", "list", "--json", "--", session]) { [weak self] out in
            guard let self else { return }
            self.loading = false
            guard let result = out.decode(WordQuestions.self) else {
                self.error = out.failure
                return
            }
            self.questions = result.questions
            self.terms = result.terms
            self.txtPath = result.txt
            self.glossaryPath = result.glossary
            self.glossaryError = result.glossaryOk ? nil : result.glossaryError
        }
    }

    /// Термины глоссария, начинающиеся с набранного.
    func hints(for id: String) -> [String] {
        let text = (typed[id] ?? "").trimmingCharacters(in: .whitespaces).lowercased()
        guard !text.isEmpty else { return [] }
        return terms.filter { $0.lowercased().hasPrefix(text) && $0.lowercased() != text }.prefix(4).map { $0 }
    }

    /// Это термин: исправить слово в стенограмме и запомнить вариант в глоссарии.
    func fix(_ q: WordQuestion, as raw: String) {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        // «pelican» и «Pelican» — один термин: берём написание из глоссария.
        let term = terms.first { $0.lowercased() == trimmed.lowercased() } ?? trimmed
        answer(q, ["--to=" + term])
    }

    /// Это обычное слово: больше о нём не спрашивать (уходит в исключения глоссария).
    func keep(_ q: WordQuestion) { answer(q, ["--keep"]) }

    /// Не знаю: снять вопрос у этой встречи, глоссарий не трогать.
    func skip(_ q: WordQuestion) { answer(q, ["--skip"]) }

    private func answer(_ q: WordQuestion, _ how: [String]) {
        guard !busy.contains(q.id) else { return }
        busy.insert(q.id)
        rowErrors[q.id] = nil
        EngineCLI.async(config, ["words", "answer"] + how + ["--", session, q.id]) { [weak self] out in
            guard let self else { return }
            self.busy.remove(q.id)
            guard let result = out.decode(WordAnswer.self) else {
                self.rowErrors[q.id] = out.failure
                return
            }
            self.notes.append(result.note)
            self.questions.removeAll { $0.id == q.id }
            if let to = result.to, result.learned != nil, !self.terms.contains(to) {
                self.terms = (self.terms + [to]).sorted { $0.lowercased() < $1.lowercased() }
            }
            self.onChanged()
        }
    }

    func toggle(_ place: WordPlace) {
        guard let path = place.clip else { return }
        if playing == path {
            stopPlayback()
            return
        }
        stopPlayback()
        do {
            let p = try AVAudioPlayer(contentsOf: URL(fileURLWithPath: path))
            p.delegate = self
            p.play()
            player = p
            playing = path
        } catch {
            rowErrors["__player"] = "не удалось проиграть фрагмент: \(error.localizedDescription)"
        }
    }

    func stopPlayback() {
        player?.stop()
        player = nil
        playing = nil
    }

    func openGlossary() {
        guard let glossaryPath, FileManager.default.fileExists(atPath: glossaryPath) else { return }
        SettingsModel.openInEditor(glossaryPath)
    }

    nonisolated func audioPlayerDidFinishPlaying(_ player: AVAudioPlayer, successfully flag: Bool) {
        onMain { [weak self] in self?.playing = nil }
    }
}

struct WordsView: View {
    @ObservedObject var model: WordsModel

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            if model.loading {
                ProgressView("Готовлю фрагменты…")
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else if let error = model.error {
                VStack(alignment: .leading, spacing: 10) {
                    Text("Не удалось получить список слов").font(.headline)
                    Text(error).font(.callout).foregroundStyle(.secondary).textSelection(.enabled)
                    Button("Повторить") { model.load() }
                }
                .padding(20)
                .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
            } else {
                ScrollView {
                    VStack(alignment: .leading, spacing: 14) {
                        if let e = model.glossaryError {
                            Label("Глоссарий не читается: \(e)", systemImage: "exclamationmark.triangle")
                                .font(.callout).foregroundStyle(.red).textSelection(.enabled)
                        }
                        ForEach(model.notes, id: \.self) { note in
                            Label(note, systemImage: "checkmark.circle").font(.callout).foregroundStyle(.secondary)
                        }
                        if let e = model.rowErrors["__player"] {
                            Text(e).font(.callout).foregroundStyle(.red)
                        }
                        if model.questions.isEmpty {
                            Text(model.notes.isEmpty ? "На этой встрече вопросов о словах нет." : "Больше вопросов нет.")
                                .font(.headline).padding(.top, 6)
                        }
                        ForEach(model.questions) { q in
                            WordCard(model: model, question: q)
                        }
                    }
                    .padding(16)
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
                Divider()
                HStack {
                    if let txt = model.txtPath {
                        Button("Открыть стенограмму") { NSWorkspace.shared.open(URL(fileURLWithPath: txt)) }
                    }
                    Button("Открыть глоссарий") { model.openGlossary() }
                    Spacer()
                    Text("Ответ исправит слово в стенограмме этой встречи и запишется в глоссарий — дальше такое слово исправится само.")
                        .font(.caption).foregroundStyle(.secondary).multilineTextAlignment(.trailing)
                }
                .padding(10)
            }
        }
        .frame(minWidth: 600, minHeight: 440)
        .onAppear { model.load() }
        .onDisappear { model.stopPlayback() }
    }
}

private struct WordCard: View {
    @ObservedObject var model: WordsModel
    let question: WordQuestion

    private var text: Binding<String> {
        Binding(get: { model.typed[question.id] ?? "" }, set: { model.typed[question.id] = $0 })
    }

    var body: some View {
        let busy = model.busy.contains(question.id)
        GroupBox {
            VStack(alignment: .leading, spacing: 8) {
                Text(question.title).font(.headline).textSelection(.enabled)
                if question.places.allSatisfy({ $0.clip == nil }) {
                    Text("Послушать нельзя: звука этой встречи уже нет.").font(.caption).foregroundStyle(.secondary)
                }
                ForEach(question.places) { place in
                    HStack(alignment: .firstTextBaseline, spacing: 8) {
                        Button {
                            model.toggle(place)
                        } label: {
                            Image(systemName: model.playing != nil && model.playing == place.clip ? "stop.fill" : "play.fill").frame(width: 14)
                        }
                        .disabled(place.clip == nil)
                        .help("Послушать, как это звучит")
                        VStack(alignment: .leading, spacing: 2) {
                            Text(place.caption).font(.caption).foregroundStyle(.secondary)
                            Text("«\(place.text)»").font(.callout).lineLimit(3).fixedSize(horizontal: false, vertical: true)
                        }
                    }
                }
                if !question.suggestions.isEmpty {
                    HStack(spacing: 8) {
                        ForEach(question.suggestions) { s in
                            Button(s.button) { model.fix(question, as: s.term) }.disabled(busy)
                        }
                    }
                }
                HStack(spacing: 8) {
                    TextField("Как писать", text: text)
                        .textFieldStyle(.roundedBorder).frame(width: 170)
                        .onSubmit { model.fix(question, as: text.wrappedValue) }
                    if !model.terms.isEmpty {
                        Menu("Из глоссария") {
                            ForEach(model.terms, id: \.self) { term in
                                Button(term) { model.typed[question.id] = term }
                            }
                        }
                        .fixedSize()
                    }
                    Button("Исправить") { model.fix(question, as: text.wrappedValue) }
                        .disabled(text.wrappedValue.trimmingCharacters(in: .whitespaces).isEmpty || busy)
                    Button("Обычное слово") { model.keep(question) }.disabled(busy)
                        .help("Оставить как есть и больше не спрашивать: слово уйдёт в исключения глоссария")
                    Button("Пропустить") { model.skip(question) }.disabled(busy)
                        .help("Снять вопрос у этой встречи, глоссарий не менять")
                    if busy { ProgressView().controlSize(.small) }
                }
                let hints = model.hints(for: question.id)
                if !hints.isEmpty {
                    HStack(spacing: 6) {
                        Text("В глоссарии есть:").font(.caption).foregroundStyle(.secondary)
                        ForEach(hints, id: \.self) { hint in
                            Button(hint) { model.typed[question.id] = hint }.buttonStyle(.link).font(.caption)
                        }
                    }
                }
                if let e = model.rowErrors[question.id] {
                    Text(e).font(.caption).foregroundStyle(.red).textSelection(.enabled)
                }
            }
            .padding(6)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }
}
