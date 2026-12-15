/* Source-level Java symbol evidence using the JDK compiler public APIs. */
import com.sun.source.tree.ClassTree;
import com.sun.source.tree.CompilationUnitTree;
import com.sun.source.tree.MethodInvocationTree;
import com.sun.source.tree.MethodTree;
import com.sun.source.tree.NewClassTree;
import com.sun.source.util.JavacTask;
import com.sun.source.util.TreePathScanner;
import com.sun.source.util.Trees;
import java.nio.charset.StandardCharsets;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Base64;
import java.util.List;
import javax.lang.model.element.Element;
import javax.lang.model.element.ElementKind;
import javax.lang.model.element.ExecutableElement;
import javax.lang.model.element.Modifier;
import javax.lang.model.element.TypeElement;
import javax.tools.DiagnosticCollector;
import javax.tools.JavaCompiler;
import javax.tools.JavaFileObject;
import javax.tools.StandardJavaFileManager;
import javax.tools.ToolProvider;

/** Emit compiler-resolved Java declarations and references as tab-delimited records. */
public final class JavaSemanticProbe {
    private static String encode(String value) {
        return Base64.getEncoder().encodeToString(value.getBytes(StandardCharsets.UTF_8));
    }

    private static String symbol(ExecutableElement element) {
        Element owner = element.getEnclosingElement();
        if (!(owner instanceof TypeElement type)) {
            throw new IllegalArgumentException("Executable owner is not a type");
        }
        List<String> parameters = new ArrayList<>();
        element.getParameters().forEach(p -> parameters.add(p.asType().toString()));
        return type.getQualifiedName() + "#" + element.getSimpleName()
                + "(" + String.join(",", parameters) + ")";
    }

    private static void record(String kind, String... fields) {
        StringBuilder line = new StringBuilder(kind);
        for (String field : fields) {
            line.append('\t').append(encode(field));
        }
        System.out.println(line);
    }

    /** Invoke the real javac parser and symbol resolver on a staged source-set. */
    public static void main(String[] args) throws Exception {
        if (args.length < 2) {
            throw new IllegalArgumentException("Expected source root and at least one Java source");
        }
        Path sourceRoot = Path.of(args[0]).toRealPath();
        int index = 1;
        List<String> options = new ArrayList<>(List.of("-proc:none", "-implicit:none", "-encoding", "UTF-8"));
        while (index < args.length && args[index].startsWith("--")) {
            String option = args[index++];
            if (!option.equals("--class-path") && !option.equals("--module-path")) {
                throw new IllegalArgumentException("Unsupported compiler option " + option);
            }
            if (index >= args.length) {
                throw new IllegalArgumentException("Missing compiler option value");
            }
            options.add(option);
            options.add(args[index++]);
        }
        List<Path> paths = new ArrayList<>();
        while (index < args.length) {
            Path source = Path.of(args[index++]).toRealPath();
            if (!source.startsWith(sourceRoot) || !source.toString().endsWith(".java")) {
                throw new IllegalArgumentException("Source outside staged Snapshot: " + source);
            }
            paths.add(source);
        }
        if (paths.isEmpty()) {
            throw new IllegalArgumentException("No Java sources supplied");
        }
        JavaCompiler compiler = ToolProvider.getSystemJavaCompiler();
        if (compiler == null) {
            throw new IllegalStateException("JDK compiler unavailable");
        }
        DiagnosticCollector<JavaFileObject> diagnostics = new DiagnosticCollector<>();
        try (StandardJavaFileManager manager = compiler.getStandardFileManager(diagnostics, null, StandardCharsets.UTF_8)) {
            Iterable<? extends JavaFileObject> units = manager.getJavaFileObjectsFromPaths(paths);
            JavacTask task = (JavacTask) compiler.getTask(null, manager, diagnostics, options, null, units);
            Iterable<? extends CompilationUnitTree> parsed = task.parse();
            task.analyze();
            boolean errors = diagnostics.getDiagnostics().stream().anyMatch(d -> d.getKind() == javax.tools.Diagnostic.Kind.ERROR);
            if (errors) {
                for (var diagnostic : diagnostics.getDiagnostics()) {
                    System.err.println(diagnostic.toString());
                }
                System.exit(2);
            }
            Trees trees = Trees.instance(task);
            for (CompilationUnitTree unit : parsed) {
                Path file = Path.of(unit.getSourceFile().toUri()).toRealPath();
                if (!file.startsWith(sourceRoot)) {
                    throw new IllegalArgumentException("Parsed source outside Snapshot");
                }
                String path = sourceRoot.relativize(file).toString().replace('\\', '/');
                new TreePathScanner<Void, Void>() {
                    private String caller = "";

                    private String line(com.sun.source.tree.Tree tree) {
                        long offset = trees.getSourcePositions().getStartPosition(unit, tree);
                        return offset < 0 ? "0" : Long.toString(unit.getLineMap().getLineNumber(offset));
                    }

                    @Override public Void visitClass(ClassTree tree, Void unused) {
                        Element element = trees.getElement(getCurrentPath());
                        if (element instanceof TypeElement type) {
                            record("TYPE", path, type.getQualifiedName().toString(), line(tree),
                                    type.getSuperclass().toString(), type.getInterfaces().toString());
                        }
                        return super.visitClass(tree, unused);
                    }

                    @Override public Void visitMethod(MethodTree tree, Void unused) {
                        String previous = caller;
                        Element element = trees.getElement(getCurrentPath());
                        if (element instanceof ExecutableElement executable) {
                            caller = symbol(executable);
                            record("METHOD", path, caller, line(tree),
                                    executable.getReturnType().toString(), executable.getModifiers().toString());
                        }
                        try {
                            return super.visitMethod(tree, unused);
                        } finally {
                            caller = previous;
                        }
                    }

                    @Override public Void visitMethodInvocation(MethodInvocationTree tree, Void unused) {
                        Element element = trees.getElement(getCurrentPath());
                        if (element instanceof ExecutableElement executable) {
                            String dispatch = executable.getModifiers().contains(Modifier.STATIC)
                                    || executable.getModifiers().contains(Modifier.PRIVATE)
                                    || executable.getModifiers().contains(Modifier.FINAL)
                                    || executable.getKind() == ElementKind.CONSTRUCTOR
                                    ? "DIRECT" : "MAY_DISPATCH";
                            record("CALL", path, caller, symbol(executable), line(tree), dispatch);
                        }
                        return super.visitMethodInvocation(tree, unused);
                    }

                    @Override public Void visitNewClass(NewClassTree tree, Void unused) {
                        Element element = trees.getElement(getCurrentPath());
                        if (element instanceof ExecutableElement executable) {
                            record("CALL", path, caller, symbol(executable), line(tree), "DIRECT");
                        }
                        return super.visitNewClass(tree, unused);
                    }
                }.scan(unit, null);
            }
        }
    }
}
