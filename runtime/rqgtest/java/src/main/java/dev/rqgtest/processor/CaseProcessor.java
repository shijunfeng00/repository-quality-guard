package dev.rqgtest.processor;

import dev.rqgtest.CaseContract;
import java.util.Set;
import javax.annotation.processing.AbstractProcessor;
import javax.annotation.processing.RoundEnvironment;
import javax.annotation.processing.SupportedAnnotationTypes;
import javax.annotation.processing.SupportedSourceVersion;
import javax.lang.model.SourceVersion;
import javax.lang.model.element.Element;
import javax.lang.model.element.ElementKind;
import javax.lang.model.element.TypeElement;
import javax.lang.model.type.TypeMirror;
import javax.tools.Diagnostic;

/** Enforce the two direct roots even when the user omits @CaseContract. */
@SupportedAnnotationTypes("*")
@SupportedSourceVersion(SourceVersion.RELEASE_17)
public final class CaseProcessor extends AbstractProcessor {
    @Override public boolean process(Set<? extends TypeElement> annotations, RoundEnvironment round) {
        if (round.processingOver()) return false;
        TypeElement normal = processingEnv.getElementUtils().getTypeElement("dev.rqgtest.TestCase");
        TypeElement stateful = processingEnv.getElementUtils().getTypeElement("dev.rqgtest.StatefulTestCase");
        if (normal == null || stateful == null) return false;
        for (Element root : round.getRootElements()) scan(root, normal, stateful);
        return false;
    }

    private void scan(Element element, TypeElement normal, TypeElement stateful) {
        if (element.getKind() == ElementKind.CLASS) {
            TypeElement type = (TypeElement) element;
            TypeMirror erasure = processingEnv.getTypeUtils().erasure(type.asType());
            boolean isCase = processingEnv.getTypeUtils().isAssignable(erasure, processingEnv.getTypeUtils().erasure(normal.asType())) ||
                processingEnv.getTypeUtils().isAssignable(erasure, processingEnv.getTypeUtils().erasure(stateful.asType()));
            if (isCase && !type.equals(normal) && !type.equals(stateful)) {
                String parent = processingEnv.getTypeUtils().erasure(type.getSuperclass()).toString();
                if (!parent.equals(normal.getQualifiedName().toString()) && !parent.equals(stateful.getQualifiedName().toString())) {
                    error(element, "Case must directly extend TestCase or StatefulTestCase");
                } else if (type.getModifiers().contains(javax.lang.model.element.Modifier.ABSTRACT)) {
                    error(element, "User Case must be a concrete direct leaf");
                } else if (type.getAnnotation(CaseContract.class) == null) {
                    error(element, "User Case must declare @CaseContract");
                }
            }
        }
        for (Element child : element.getEnclosedElements()) {
            if (child.getKind() == ElementKind.CLASS) scan(child, normal, stateful);
        }
    }

    private void error(Element element, String message) {
        processingEnv.getMessager().printMessage(Diagnostic.Kind.ERROR, message, element);
    }
}
