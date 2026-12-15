// Command-line Go source semantics using go list export data and go/types.
package main

import (
	"encoding/base64"
	"encoding/json"
	"fmt"
	"go/ast"
	"go/importer"
	"go/parser"
	"go/token"
	"go/types"
	"io"
	"os"
	"path/filepath"
	"strings"
)

type packageInfo struct {
	ImportPath string
	Dir        string
	GoFiles    []string
	CgoFiles   []string
	Export     string
	GoVersion  string
	Module     *struct{ Path string }
	Error      *struct{ Err string }
	DepsErrors []struct{ Err string }
}

type observed struct {
	kind   string
	fields []string
}

func emit(kind string, values ...string) {
	fmt.Print(kind)
	for _, value := range values {
		fmt.Print("\t", base64.StdEncoding.EncodeToString([]byte(value)))
	}
	fmt.Println()
}

func main() {
	if len(os.Args) != 3 {
		panic("Expected staging root and go list JSON path")
	}
	root, err := filepath.EvalSymlinks(os.Args[1])
	if err != nil {
		panic(err)
	}
	file, err := os.Open(os.Args[2])
	if err != nil {
		panic(err)
	}
	defer file.Close()
	decoder := json.NewDecoder(file)
	packages := make([]packageInfo, 0)
	exports := make(map[string]string)
	for {
		var item packageInfo
		if err := decoder.Decode(&item); err == io.EOF {
			break
		} else if err != nil {
			panic(err)
		}
		if item.Error != nil {
			panic(item.Error.Err)
		}
		if len(item.DepsErrors) != 0 {
			panic(item.DepsErrors[0].Err)
		}
		if item.Export != "" {
			exports[item.ImportPath] = item.Export
		}
		packages = append(packages, item)
	}
	lookup := func(path string) (io.ReadCloser, error) {
		exported := exports[path]
		if exported == "" {
			return nil, fmt.Errorf("missing compiler export for %s", path)
		}
		return os.Open(exported)
	}
	fset := token.NewFileSet()
	imported := importer.ForCompiler(fset, "gc", lookup)
	output := make([]observed, 0)
	for _, pkg := range packages {
		relative, err := filepath.Rel(root, pkg.Dir)
		if err != nil || relative == ".." || strings.HasPrefix(relative, ".."+string(filepath.Separator)) || filepath.IsAbs(relative) {
			continue
		}
		if pkg.Module == nil || len(pkg.GoFiles) == 0 {
			continue
		}
		if len(pkg.CgoFiles) != 0 {
			panic("cgo requires an independent native build contract")
		}
		files := make([]*ast.File, 0, len(pkg.GoFiles))
		for _, name := range pkg.GoFiles {
			absolute := filepath.Join(pkg.Dir, name)
			file, err := parser.ParseFile(fset, absolute, nil, parser.AllErrors|parser.ParseComments)
			if err != nil {
				panic(err)
			}
			files = append(files, file)
		}
		info := &types.Info{Defs: make(map[*ast.Ident]types.Object), Uses: make(map[*ast.Ident]types.Object), Selections: make(map[*ast.SelectorExpr]*types.Selection)}
		config := &types.Config{Importer: imported, GoVersion: pkg.GoVersion}
		_, err = config.Check(pkg.ImportPath, fset, files, info)
		if err != nil {
			panic(err)
		}
		for _, file := range files {
			source, err := filepath.Rel(root, fset.Position(file.Pos()).Filename)
			if err != nil || strings.HasPrefix(source, "..") {
				panic("Go compiler source escaped snapshot")
			}
			source = filepath.ToSlash(source)
			output = append(output, observed{"SOURCE", []string{source, pkg.ImportPath}})
			for _, declaration := range file.Decls {
				switch decl := declaration.(type) {
				case *ast.GenDecl:
					for _, spec := range decl.Specs {
						typeSpec, ok := spec.(*ast.TypeSpec)
						if !ok {
							continue
						}
						obj := info.Defs[typeSpec.Name]
						if obj == nil {
							panic("Unresolved Go type definition")
						}
						output = append(output, observed{"TYPE", []string{source, obj.String(), fmt.Sprint(fset.Position(decl.Pos()).Line), pkg.ImportPath}})
						if interfaceType, ok := typeSpec.Type.(*ast.InterfaceType); ok {
							for _, method := range interfaceType.Methods.List {
								for _, methodName := range method.Names {
									function, ok := info.Defs[methodName].(*types.Func)
									if !ok {
										panic("Unresolved Go interface method definition")
									}
									output = append(output, observed{"METHOD", []string{source, function.FullName(), fmt.Sprint(fset.Position(methodName.Pos()).Line), pkg.ImportPath}})
								}
							}
						}
					}
				case *ast.FuncDecl:
					fn, ok := info.Defs[decl.Name].(*types.Func)
					if !ok {
						panic("Unresolved Go function declaration")
					}
					name := fn.FullName()
					output = append(output, observed{"FUNC", []string{source, name, fmt.Sprint(fset.Position(decl.Pos()).Line), pkg.ImportPath}})
					if decl.Body != nil {
						collectCalls(decl.Body, name, source, fset, info, &output)
					}
				}
			}
		}
	}
	for _, item := range output {
		emit(item.kind, item.fields...)
	}
}

func collectCalls(node ast.Node, caller, source string, fset *token.FileSet, info *types.Info, result *[]observed) {
	ast.Inspect(node, func(item ast.Node) bool {
		if item == nil {
			return false
		}
		if closure, ok := item.(*ast.FuncLit); ok {
			closureName := fmt.Sprintf("%s@closure:%d", caller, fset.Position(closure.Pos()).Offset)
			*result = append(*result, observed{"CLOSURE", []string{source, closureName, fmt.Sprint(fset.Position(closure.Pos()).Line), caller}})
			collectCalls(closure.Body, closureName, source, fset, info, result)
			return false
		}
		call, ok := item.(*ast.CallExpr)
		if !ok {
			return true
		}
		expression := call.Fun
		for {
			if indexed, ok := expression.(*ast.IndexExpr); ok {
				expression = indexed.X
				continue
			}
			if indexed, ok := expression.(*ast.IndexListExpr); ok {
				expression = indexed.X
				continue
			}
			break
		}
		var target types.Object
		switch fn := expression.(type) {
		case *ast.Ident:
			target = info.Uses[fn]
		case *ast.SelectorExpr:
			target = info.Uses[fn.Sel]
		}
		if function, ok := target.(*types.Func); ok {
			dispatch := "DIRECT"
			if selector, ok := expression.(*ast.SelectorExpr); ok {
				if selection := info.Selections[selector]; selection != nil && selection.Kind() == types.MethodVal {
					// Go method values can be dispatched through an interface.
					if _, ok := selection.Recv().Underlying().(*types.Interface); ok {
						dispatch = "MAY_DISPATCH"
					}
				}
			}
			*result = append(*result, observed{"CALL", []string{source, caller, function.FullName(), fmt.Sprint(fset.Position(call.Pos()).Line), dispatch}})
		}
		return true
	})
}
